"""Offline only. All stores, transports, user checks and recipients are simulated."""
import asyncio
import copy
import tempfile
import json
from pathlib import Path
from contextlib import nullcontext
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

    def test_event_and_reconnect_reuse_the_same_cursor(self):
        events=[]
        tech,run,note=self.technical(events)
        box=self.files['ruri-technical.dpapi']
        box['room']['phase']='ready'
        self.state['pin']=box['pin']
        self.state['inbox']['route']=n.key('inbox',box['pin'],tech)
        events.append(note(11,'给Codex：【议题 study471 第1轮】读书'))
        async def connected(conn,sid,ready,process):
            self.assertEqual(sid,tech)
            self.assertTrue(ready())
            await process(self.state,1)
            await process(self.state,2)
        def subscribe():
            asyncio.run(n.technical_poll(self.state,lambda s:None,lambda:True,self.answer,listen=connected))
        subscribe()
        subscribe()
        self.answer.assert_called_once()
        self.conn.send_chat.assert_awaited_once()
        entry=next(iter(self.state['inbox']['returns'].values()))
        self.assertEqual(entry['audit']['trigger'],'event')
        box['room']['phase']='creating'
        with self.assertRaisesRegex(ValueError,'technical binding'):
            subscribe()
        self.conn.send_chat.assert_awaited_once()

    def test_failed_turn_is_not_replayed_or_routed_to_another_chat(self):
        events=[]
        tech,run,note=self.technical(events)
        self.answer.side_effect=RuntimeError('do not disclose')
        events.append(note(11,'给Codex：【议题 lost0102 第1轮】【联调】失败处理'))
        run()
        self.assertEqual(self.state['inbox']['error'],'RuntimeError')
        self.assertNotIn('do not disclose',self.conn.send_chat.await_args.args[0])
        self.assertEqual(self.conn.send_chat.await_args.kwargs['session_id'],tech)
        run()
        self.answer.assert_called_once()
        self.conn.send_chat.assert_awaited_once()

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

    def test_topic_followup_and_close(self):
        events=[]
        tech,run,note=self.technical(events)
        first='给Codex：【议题 abc123ef 第1轮】【子代理】两段学习各25分钟'
        events.append(note(11,first,'origin'))
        run()
        self.assertTrue(self.answer.call_args.kwargs['delegation'])
        rows=self.state['inbox']['returns']
        code=next(iter(rows))
        self.assertIn('第2轮 续 '+code,self.conn.send_chat.await_args.args[0])
        follow='给Codex：【议题 abc123ef 第2轮 续 '+code+'】加5分钟休息呢'
        events.extend([note(12,first),note(13,follow.replace('abc123ef','bbbbbbbb')),
                       note(14,follow.replace('第2','第3')),note(15,follow.replace('加5分钟休息呢','两段学习各25分钟'))])
        run()
        self.answer.assert_called_once()
        events.append(note(16,follow,'ticket'))
        run()
        self.assertEqual(self.answer.call_count,2)
        self.assertEqual(self.answer.call_args.kwargs['history'],[['两段学习各25分钟','先复现，再修改。']])
        self.assertFalse(self.answer.call_args.kwargs['delegation'])
        self.assertEqual(n.return_status(self.state['inbox'])['continued'],1)
        self.assertNotIn('history',rows[code])
        new=next(reversed(rows))
        events.extend([note(17,follow),note(18,'咨询回执 '+new+' 已转达','ticket'),
                       note(19,follow.replace(code,new).replace('第2','第3'))])
        run()
        self.assertEqual(self.answer.call_count,2)
        self.assertNotIn('history',rows[new])

    def test_topic_internal_independent_and_uncertain(self):
        events=[]
        tech,run,note=self.technical(events)
        events.append(note(11,'给Codex：【议题 x123abcd 第1轮】【联调】写作'))
        self.conn.send_chat.side_effect=TimeoutError
        with self.assertRaises(TimeoutError):
            run()
        self.assertNotIn('原私聊',self.conn.send_chat.await_args.args[0])
        code=next(iter(self.state['inbox']['returns']))
        events.append(note(12,f'给Codex：【议题 x123abcd 第2轮 续 {code}】继续'))
        run()
        self.answer.assert_called_once()
        events.append(note(13,'给Codex：【议题 x123abce 第1轮】学习'))
        self.conn.send_chat.side_effect=None
        run()
        self.assertEqual(self.answer.call_args.kwargs['history'],[])

    def test_same_sequence_final_receipt_does_not_replay_question(self):
        events=[]
        tech,run,note=self.technical(events)
        events.append(note(11,'给Codex：【议题 learn0001 第1轮】【联调】算时长'))
        run()
        rows=self.state['inbox']['returns']
        code=next(iter(rows))
        events.append(note(12,'咨询回执 '+code))
        run()
        self.assertEqual(rows[code]['state'],'pending')
        events[-1]=note(12,'咨询回执 '+code+' 仅内部')
        run()
        self.assertEqual(rows[code]['state'],'internal')
        self.assertNotIn('history',rows[code])
        self.answer.assert_called_once()
        self.conn.send_chat.assert_awaited_once()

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


class Discussion(unittest.TestCase):
    def test_first_catchup_then_real_event(self):
        async def scenario():
            start=asyncio.Event()
            done=asyncio.Event()
            async def subscribe(sid,opened):
                opened.set()
                await start.wait()
                for name,room in [('message.user',sid),('message.assistant','other')]:
                    yield dict(type='event',event=name,payload=dict(session_id=room))
                await asyncio.sleep(0.02)
                self.assertEqual(stamps,[0])
                yield dict(type='event',event='message.assistant',payload=dict(session_id=sid))
                await done.wait()
            stamps=[]
            async def process(state,signal):
                stamps.append(signal)
                start.set()
                if signal:
                    done.set()
            conn=Mock(subscribe_chat=subscribe)
            store=Mock()
            store.load.return_value=dict(pin='pin',enabled=True)
            with patch.object(n,'_store_lock',return_value=nullcontext()):
                await asyncio.wait_for(n.watch(conn,'room',lambda: not done.is_set(),
                    process,store,'pin',Mock()),2)
            self.assertEqual(len(stamps),2)
            self.assertGreater(stamps[-1],0)
        asyncio.run(scenario())

    def test_missed_event_rechecked_without_another_subscription(self):
        async def scenario():
            done=asyncio.Event()
            stamps=[]
            async def subscribe(sid,opened):
                opened.set()
                yield dict(type='event',event='message.user',payload=dict(session_id=sid))
                await done.wait()
            async def process(state,trigger):
                stamps.append(trigger)
                if len(stamps)==2:
                    done.set()
            storage=Mock()
            storage.load.return_value=dict(pin='current',inbox={})
            with patch.object(n,'_store_lock',return_value=nullcontext()),patch.object(n,'CATCH_UP_SECONDS',0.03):
                await asyncio.wait_for(n.watch(Mock(subscribe_chat=subscribe),'room',lambda:not done.is_set(),
                    process,storage,'current',Mock()),2)
            self.assertEqual(stamps,[0,0])
        asyncio.run(scenario())

    def test_listener_exits_when_existing_maintenance_takes_over(self):
        async def scenario():
            root=Path(folder)
            state=Mock()
            state.load.return_value=dict(pin='current',inbox=dict(position=2))
            owner=Mock()
            owner.load.return_value=None
            health=Mock()
            def load(path):
                return {'ruri-inbox.dpapi':state,'maintenance.dpapi':owner,'discussion-status.dpapi':health}[path.name]
            async def poll(item,save,allowed,answer,listen):
                self.assertTrue(allowed())
                owner.load.return_value=dict(inbox={})
                self.assertFalse(allowed())
                raise ConnectionError('disconnected')
            with patch.multiple(n,ROOT=root,Sealed=load,technical_poll=AsyncMock(side_effect=poll)):
                await asyncio.wait_for(n.listen_inbox(Mock()),1)
                n.technical_poll.assert_awaited_once()
            self.assertEqual(health.save.call_args.args[0]['status'],'stopped')
            state.save.assert_not_called()
        with tempfile.TemporaryDirectory() as folder:
            asyncio.run(scenario())

    def test_isolated_answer_routes_only_the_approved_profile(self):
        result=[dict(type='item.completed',item=dict(type='agent_message',phase='final_answer',text='完成')),
                dict(type='turn.completed')]
        run=Mock(return_value='\n'.join(map(json.dumps,result)).encode())
        with tempfile.TemporaryDirectory() as folder,patch.multiple(n,run=run,codex_path=lambda:'codex',
                discussion_args=lambda home,workers:['--model','demo','--effort','high','--no-subagents']):
            audit={}
            self.assertEqual(n.answer_notes(['这次'],history=[['上次','答复']],audit=audit,cwd=Path(folder)),'完成')
            args=run.call_args.args[0]
            for arg in ('--no-subagents','--no-read-memories','--ignore-user-config','read-only','--ephemeral','--json'):
                self.assertIn(arg,args)
            self.assertNotIn('--subagents',args)
            self.assertNotIn('上次',str(args))
            self.assertIn('上次',run.call_args.kwargs['body'])
            self.assertNotIn('上次',str(audit))

    def test_live_model_and_delegation(self):
        with tempfile.TemporaryDirectory() as folder:
            home=Path(folder)
            catalog=home/'magpie-desktop-models.json'
            catalog.write_text(json.dumps(dict(models=[
                dict(slug=x,visibility='list',supported_reasoning_levels=[dict(effort='high')])
                for x in ('auto/a','group/b')])))
            config=home/'config.toml'
            for model,delegate in [('auto/a',False),('group/b',True)]:
                config.write_text(f'''model="{model}"
model_reasoning_effort="high"
model_catalog_json="{catalog.name}"
[model_providers.magpie]
base_url="http://127.0.0.1:3425/v1"
wire_api="responses"
experimental_bearer_token="magpie"
http_headers={{x-openai-actor-authorization="magpie"}}
''')
                args=n.discussion_args(home,delegate)
                self.assertEqual(args[1],model)
                self.assertIn('--subagents' if delegate else '--no-subagents',args)
                self.assertIn('agents.default_subagent_reasoning_effort="high"',args)
            config.write_text(config.read_text().replace('127.0.0.1','example.org'))
            with self.assertRaises(ValueError):
                n.discussion_args(home,True)

    def test_completed_worker_required(self):
        final=dict(type='agent_message',phase='final_answer',text='result')
        spawn=dict(type='collab_tool_call',tool='spawn_agent',receiver_thread_ids=['child'],agents_states={})
        wait=dict(type='collab_tool_call',tool='wait',agents_states=dict(child=dict(status='completed')))
        def run(*items):
            events=[dict(type='item.completed',item=x) for x in items]+[dict(type='turn.completed')]
            return n.discussion_result('\n'.join(map(json.dumps,events)),True,{})
        self.assertNotEqual(run(final),'result')
        self.assertNotEqual(run(spawn,final),'result')
        self.assertEqual(run(spawn,wait,final),'result')
        with self.assertRaises(ValueError):
            run(spawn)


if __name__=="__main__":
    unittest.main()
