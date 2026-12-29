"""Run with the pinned SDK in isolated mode. No external I/O."""
import io,json,sys,unittest,uuid
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch,Mock
HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE),str(HERE.parent)]
from offline_test import REC,net,ch
from test_release6 import Memory
import paired


class Paired(unittest.TestCase):
    def setUp(self):
        self.store=Memory()
        self.pin='test-pin'
        self.rec=dict(REC,session=str(uuid.uuid4()))
        self.excluded={self.rec['session'],str(uuid.uuid4()),str(uuid.uuid4())}

    def tearDown(self):
        self.assertEqual(net,[])

    def setup_room(self):
        return paired.prepare(self.store,self.rec,self.pin,self.excluded,True)

    def test_separate(self):
        s=self.setup_room()
        self.assertNotIn(s['sid'],self.excluded)
        self.assertNotIn(REC['access'],str(self.store.value))
        self.assertNotIn('refresh',str(self.store.value))
        self.assertEqual(s,self.setup_room())
        self.store.value['room']['phase']='ready'
        self.assertEqual(paired.prepare(self.store,self.rec,self.pin,self.excluded,False)['sid'],s['sid'])
        with self.assertRaises(ch.Blocked):self.setup_room()

    def test_no_auto_create(self):
        with self.assertRaises(ch.Blocked):paired.prepare(self.store,self.rec,self.pin,self.excluded,False)
        self.assertIsNone(self.store.value)

    def test_ambiguous_no_replay(self):
        self.setup_room();self.store.value['room']['phase']='creating'
        with self.assertRaises(ch.Blocked):self.setup_room()
        self.assertEqual(paired.prepare(self.store,self.rec,self.pin,self.excluded,False)['phase'],'creating')

    def test_cross_routing(self):
        self.setup_room();self.store.value['room']['phase']='ready'
        for sid in self.excluded:
            self.store.value['room']['sid']=sid
            with self.assertRaises(ch.Blocked):paired.prepare(self.store,self.rec,self.pin,self.excluded,False)

    def test_state_change(self):
        self.setup_room();self.store.value['room']['phase']='ready'
        for rec,pin in [(dict(self.rec,vm='other'),self.pin),(dict(self.rec,node='second'),self.pin),(self.rec,'other')]:
            with self.assertRaises(ch.Blocked):paired.prepare(self.store,rec,pin,self.excluded,False)

    def test_runtime_sources(self):
        with patch.multiple(paired,APP=HERE.parent,CARE=HERE):
            paired.installed()
            with patch.object(paired,'CARE',HERE.parent):
                with self.assertRaisesRegex(ch.Blocked,'wrong_runtime'):paired.installed()
            with patch.object(paired,'APP',HERE):
                with self.assertRaisesRegex(ch.Blocked,'wrong_runtime'):paired.installed()

    def test_no_peer_from_transport_or_unrelated_feedback(self):
        record=Mock()
        query=[dict(op=ch.ASK,question='技术交流')]
        ack=dict(op=ch.ASK,status='reply',matched='tag',data='测试')
        for frame in (dict(ack,status='reply_unconfirmed'),dict(ack,matched=''),dict(ack,op=ch.READ),
                      dict(ack,matched='room_tag'),dict(status='connected')):
            paired.observe_reply(frame,query,False,record)
        for ops in ([],query*2,[dict(op=ch.ASK,test='mailbox')],[dict(op=ch.ASK,test='mail_result')]):
            paired.observe_reply(ack,ops,False,record)
            self.assertFalse(paired.automatic_query(ops))
        paired.observe_reply(ack,query,True,record)
        record.assert_not_called()
        paired.observe_reply(ack,query,False,record)
        record.assert_called_once_with(True)
        record.reset_mock()
        paired.observe_reply(dict(error='peer_declined'),query,False,record)
        record.assert_called_once_with(False)

    def test_peer_bound_to_pin_and_room(self):
        s=self.setup_room();self.store.value['room']['phase']='ready'
        self.store.value['peer']=paired.proof(self.pin,s['sid'])
        paired.prepare(self.store,self.rec,self.pin,self.excluded,False)
        for pin,room in [('other',s['sid']),(self.pin,str(uuid.uuid4()))]:
            self.store.value['peer']=paired.proof(pin,room)
            with self.assertRaisesRegex(ch.Blocked,'wrong_peer'):
                paired.prepare(self.store,self.rec,self.pin,self.excluded,False)

    def test_discussion_only_on_live_and_never_changes_peer(self):
        cmd=dict(op=ch.ASK,discussion='怎样安排复习？\n哪些决定需要本人确认？')
        raw=json.dumps(cmd).encode()
        with self.assertRaises(ch.Blocked):ch.parse(raw)  # V6
        with patch.object(paired,'run',return_value=True) as run,patch.object(paired,'print_json'), \
                patch.object(sys,'stdin',Mock(buffer=io.BytesIO(raw))):
            self.assertEqual(paired.main(['--consult']),2)
            run.assert_not_called()
            sys.stdin.buffer.seek(0)
            self.assertEqual(paired.main(['--live']),0)
            run.assert_called_once_with(False,[cmd],automatic=False)
        for extra in (dict(test='simulation'),dict(question='问题'),dict(sid='other'),
                      *(dict(discussion=x) for x in ('',None,42,'正文\n密码','正文\nR1 '+'a'*16))):
            with self.assertRaises(ch.Blocked):ch.parse(json.dumps(dict(cmd,**extra)),allow_discussion=True)
        for create,automatic,ops in ((True,False,[cmd]),(False,True,[cmd]),
                                     (False,False,[dict(op=ch.ASK,test='simulation'),cmd])):
            with self.assertRaisesRegex(ch.Blocked,'invalid_discussion'):
                paired.run(create,ops,automatic=automatic)
        record=Mock()
        for row in (dict(op=ch.ASK,status='reply',matched='tag',data='请本人确认'),dict(error='peer_declined')):
            paired.observe_reply(row,[cmd],False,record)
        record.assert_not_called()

    def test_listener_requires_initialized_and_unmanaged_inbox(self):
        root=HERE/'virtual'/'private'
        manual,managed=Memory(),Memory()
        def sealed(path):
            return {'maintenance.dpapi':managed,'ruri-inbox.dpapi':manual}[path.name]
        with patch.multiple(paired,BASE=root.parent,ROOT=root,secure_folder=Mock(),installed=Mock(),
                            clean_environment=Mock(),Sealed=sealed,_store_lock=lambda path:nullcontext()), \
                patch('inbox.listen_inbox') as listen:
            with self.assertRaisesRegex(ch.Blocked,'initialize_inbox_first'):
                paired.run(False,[],listen=True)
            manual.value={'inbox':{'position':10}}
            managed.value=dict(inbox={})
            with self.assertRaisesRegex(ch.Blocked,'already_managed'):
                paired.run(False,[],listen=True)
            listen.assert_not_called()
            managed.value=None
            self.assertEqual(paired.main(['--listen']),0)
            listen.assert_awaited_once_with(paired.answer)

    def test_manual_inbox_reuses_cursor_and_rejects_second_reader(self):
        from contextlib import redirect_stdout
        import io
        from unittest.mock import AsyncMock
        import inbox
        root=HERE/'virtual'/'private'
        managed,manual=Memory(),Memory()
        def sealed(path):
            return {'maintenance.dpapi':managed,'ruri-inbox.dpapi':manual}[path.name]
        async def poll(item,save,owned,answer,*,baseline):
            self.assertTrue(owned())
            self.assertEqual(baseline,manual.value is None)
            item['inbox']['position']=9
            save(item)
        with patch.multiple(paired,ROOT=root,Sealed=sealed,_store_lock=lambda path:nullcontext()), \
                patch.object(inbox,'technical_poll',new=AsyncMock(side_effect=poll)) as check, \
                patch.object(inbox,'answer_notes') as answer,redirect_stdout(io.StringIO()):
            for _ in range(2):
                self.assertTrue(paired.inbox_once('pin','room',lambda:True))
            self.assertEqual(manual.value['inbox']['position'],9)
            with self.assertRaisesRegex(ch.Blocked,'wrong_binding'):
                paired.inbox_once('pin','other',lambda:True)
            managed.value=dict(inbox={})
            with self.assertRaisesRegex(ch.Blocked,'already_managed'):
                paired.inbox_once('pin','room',lambda:True)
            self.assertEqual(check.await_count,2)
            answer.assert_not_called()

    def test_maintenance_waits_for_matching_reply(self):
        root=HERE/'virtual'/'private'
        query=[dict(op=ch.ASK,question='虚构技术问答')]
        discussion=[dict(op=ch.ASK,discussion='怎样安排复习？')]
        exercise=[dict(op=ch.ASK,test='simulation')]
        policy=dict(owner='sample',account='example')
        review=Memory(dict(review_channel=dict(session=str(uuid.uuid4()))))
        personal=str(uuid.uuid4())
        self.pin=paired.key('v14-technical','sample','example','bot',self.rec['node'],self.rec['vm'],personal)
        state=self.setup_room();self.store.value['room']['phase']='ready'
        def sealed(path):
            return {'policy.dpapi':Memory(policy),'ruri-technical.dpapi':self.store,
                    'journal-'+paired.key(policy)[:24]+'.dpapi':review}[path.name]
        route=Mock(return_value=(None,'bot',lambda:None,self.rec,personal,lambda:True))
        fake=Mock(FETCH_PATH='/fetch_vms')
        fake.fetch_vms_with_status.return_value=([],200)
        frames=[]
        entered=[]
        async def simulate(link,conn,room,save,turn,ops,create,emit,owned):
            self.assertFalse(create);self.assertTrue(owned())
            self.assertEqual(room['sid'],state['sid'])
            if ops==discussion:
                save(room)
                emit(dict(op=ch.ASK,status='reply',matched='tag',data='请本人确认'))
                emit(dict(status='unconfirmed',error='peer_declined'))
                return False
            entered.append(True)
            if len(entered)==1:
                emit(dict(op=ch.ASK,status='reply',matched='tag',data='已核对'))
                return True
            emit(dict(status='unconfirmed',error='peer_declined'))
            return False
        with patch.multiple(paired,BASE=root.parent,ROOT=root,secure_folder=Mock(),installed=Mock(),
                            clean_environment=Mock(),binding=route,Sealed=sealed,print_json=frames.append,
                            _store_lock=lambda path:nullcontext(),sdk=Mock(return_value=(None,fake)),
                            select=Mock(return_value={'vm_auth_token':'mock'}),connect=Mock(),exchange=simulate):
            with self.assertRaisesRegex(ch.Blocked,'invalid_consultation'):
                paired.run(False,query,automatic=True)
            with self.assertRaisesRegex(ch.Blocked,'discussion_peer_required'):
                paired.run(False,discussion)
            with self.assertRaisesRegex(ch.Blocked,'confirmation_pending'):
                paired.run(False,[],inbox=True)
            self.assertTrue(paired.run(False,exercise,automatic=True))
            self.assertEqual(frames,[dict(status='confirmation_pending')])
            paired.sdk.assert_not_called()
            self.assertTrue(paired.run(False,query))
            self.assertIn('peer',self.store.value)
            with patch.object(paired,'inbox_once',return_value=True) as check:
                self.assertTrue(paired.run(False,[],inbox=True))
                self.assertEqual(check.call_args.args[:2],(self.pin,state['sid']))
                self.assertTrue(check.call_args.args[2]())
            peer=self.store.value['peer']
            self.assertFalse(paired.run(False,discussion))
            self.assertEqual(self.store.value['peer'],peer)
            self.assertNotIn('请本人确认',str(self.store.value))
            self.assertNotIn('已核对',str(self.store.value))
            self.assertFalse(paired.run(False,exercise,automatic=True))
            self.assertNotIn('peer',self.store.value)
            self.assertTrue(paired.run(False,exercise,automatic=True))
            self.assertEqual(entered,[True,True])
            self.assertEqual(frames[-1],dict(status='confirmation_pending'))
            self.assertEqual(fake.fetch_vms_with_status.call_count,3)

    def test_only_a_complete_fixed_case_set_can_open_automatic_simulations(self):
        query=[dict(op=ch.ASK,test='simulation')]
        self.assertTrue(paired.automatic_query(query))
        self.assertFalse(paired.automatic_query([dict(op=ch.ASK,question='不能作为自动输入')]))
        self.assertFalse(paired.automatic_query(query*2))
        self.assertFalse(paired.automatic_query([dict(query[0],question='附加')]))
        capture=Mock()
        frame=dict(op=ch.ASK,status='reply',matched='tag',data='甲 等待原连接')
        with self.assertRaises(ValueError):paired.observe_reply(frame,query,False,capture)
        capture.assert_not_called()
        frame['data']='\n'.join(n+' 检查来源' for n in paired.CASE_CODES)
        paired.observe_reply(frame,query,False,capture)
        capture.assert_called_once_with(True)
        for invalid in (frame['data'].splitlines()[::-1], ['甲 执行代码']+frame['data'].splitlines()[1:],
                        ['甲 保持游标、保持游标']+frame['data'].splitlines()[1:]):
            capture.reset_mock()
            with self.assertRaises(ValueError):
                paired.observe_reply(dict(frame,data='\n'.join(invalid)),query,False,capture)
            capture.assert_not_called()

    def test_no_channel_override(self):
        with patch.object(paired,'run',side_effect=AssertionError('unexpected send')),patch.object(paired,'print_json'):
            self.assertEqual(paired.main(['--live','sid']),0)


if __name__=='__main__':unittest.main()
