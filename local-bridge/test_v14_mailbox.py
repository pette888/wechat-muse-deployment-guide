"""Synthetic mailbox tests. No private files or network."""
import concurrent.futures
import unittest
from unittest.mock import patch

from test_v13 import NOW,TARGET,Memory
import test_v13_scheduled as scheduled
from v14_mailbox import Mailbox,attach,signature,TTL

POST=dict(action='post',topic='direction',symptom='self_as_other',idea='verify_source',nonce='a1'*8)


def fixture(test):
    f=scheduled.Scheduled()
    f.setUp()
    test.addCleanup(f.doCleanups)
    tools=f.c.tools
    tools.online.clear()
    route=Memory(dict(session=TARGET,**{k:f.config[k] for k in ('owner','account','bot')}))
    tools.enable_personal(route,f.config)
    pin=signature(f.config,f.d.binding,route.load())
    disk=Memory(dict(pin=pin,enabled=True,items={},since=NOW))
    disk.path=f.root/'fake.dpapi'
    test.now=NOW
    box=Mailbox(disk,pin,lambda:True,lambda:test.now)
    attach(tools,box)
    return f,tools,box,disk,route


class Mail(unittest.TestCase):
    def setUp(self):
        self.f,self.tools,self.box,self.disk,self.route=fixture(self)
        self.tools.online.set()

    def call(self,p=POST,t=None):
        return self.tools.invoke('alpha.codex',p,t)

    def denied(self,p=POST,t=None):
        self.assertEqual(self.call(p,t),dict(ok=False,error='unavailable'))

    def test_routing(self):
        self.assertEqual(set(self.tools.names),{'alpha.codex','alpha.status','alpha.review'})
        before=self.f.db.load()
        with patch.object(self.tools,'review_command',side_effect=AssertionError):
            with self.tools.busy:
                self.assertTrue(self.call()['ok'])
        self.assertFalse(self.tools.review_calls or self.tools.calls)
        self.assertEqual(before,self.f.db.load())
        self.f.queue(1)
        self.assertEqual(len(self.disk.load()['items']),1)
        self.f.finish((1,))
        self.assertEqual(self.f.alerts()['count'],1)

    def test_post_retry_query(self):
        result=self.call()['payload']
        self.assertEqual(result['state'],'queued')
        token=result['receipt']
        self.assertRegex(token,'^[0-9a-f]{32}$')
        self.assertEqual(result,self.call()['payload'])
        self.denied(dict(POST,idea='wait'))
        self.assertNotIn(POST['nonce'],str(self.disk.value))
        read=dict(action='read',receipt=token)
        self.assertEqual(self.call(read)['payload'],dict(state='queued'))
        self.assertIsNone(self.box.claim(probe_only=True))
        token2,rec=self.box.claim()
        self.assertIsNone(self.box.claim())
        self.assertEqual(token2,token)
        self.assertEqual(self.call(read)['payload'],dict(state='processing'))
        self.box.finish(token,rec['lease'],'已核实方向。','codex')
        self.assertEqual(self.call(read)['payload'],dict(state='answered',via='codex',reply='已核实方向。'))
        self.assertEqual(self.call()['payload'],dict(state='answered',receipt=token))
        self.assertEqual(self.disk.value['items'][token]['read_at'],NOW)
        with self.assertRaises((ValueError,KeyError)):
            self.box.finish(token,rec['lease'],'覆盖','local')

    def test_probe_separate_challenge_and_recovery(self):
        self.call()
        token=self.call(dict(POST,topic='probe',symptom='check',nonce='d'*16))['payload']['receipt']
        token2,row=self.box.claim(probe_only=True)
        self.assertEqual(token2,token)
        self.now+=300
        token3,new=self.box.claim(probe_only=True)
        self.assertEqual(token3,token)
        with self.assertRaises(ValueError):
            self.box.finish(token,row['lease'],'late','local')
        self.box.finish(token,new['lease'],'checked','codex')
        read=dict(action='read',receipt=token)
        back=self.call(read)['payload']
        self.assertRegex(back['challenge'],'^[a-z]{10}$')
        self.assertNotIn(token,str(back))
        self.assertNotIn(new['lease'],str(self.disk.value))
        self.now+=TTL
        self.denied(read)
        self.assertIsNone(self.box.claim())
        self.assertFalse(self.disk.value['items'])

    def test_reject_extras_and_misrouting(self):
        for extra in (dict(code='noop'),dict(recipient='other'),dict(command='delete'),dict(path='x'),
                      dict(message='【重要提醒】'),dict(text='[123]'),dict(action='reply'),dict(action='read'),
                      dict(topic='other'),dict(topic='probe'),dict(symptom='abc'),dict(nonce='b'*40),
                      dict(nonce=True),dict(idea='a/b'),dict(symptom='check'),dict(idea='模拟正文')):
            with self.subTest(extra=extra):
                self.denied(dict(POST,**extra))
        for p in ('',[],None,{},dict(action='read',receipt='a'*32)):
            self.denied(p)
        for t in (-1,True,'1',0,{}):
            self.denied(t=t)
        self.assertFalse(self.disk.value['items'])
        self.assertFalse(self.tools.invoke('alpha.review',POST)['ok'])
        self.assertFalse(self.tools.invoke('alpha.unknown',POST)['ok'])
        self.assertFalse(self.tools.invoke({},POST)['ok'])

    def test_offline_and_paused(self):
        self.tools.online.clear();self.denied();self.tools.online.set()
        self.f.d.state['paused']=True;self.denied();self.f.d.state.pop('paused')
        self.f.c.feed.live=False;self.denied();self.f.c.feed.live=True
        self.f.c.feed.changed=True;self.denied();self.f.c.feed.changed=False
        self.disk.value['enabled']=False;self.denied();self.disk.value['enabled']=True
        self.box.guard=lambda:False;self.denied();self.box.guard=lambda:True
        self.disk.value['pin']='different';self.denied();self.disk.value['pin']=self.box.pin
        self.route.value['session']='elsewhere';self.denied()
        self.assertFalse(self.disk.value['items'])

    def test_generation_change_before_and_after_save(self):
        def change():
            self.tools.generation+=1
        with patch.object(self.f.c.feed,'check',side_effect=change):
            self.denied()
        self.assertFalse(self.disk.value['items'])
        save=self.disk.save
        def race(state):
            save(state)
            change()
        with patch.object(self.disk,'save',side_effect=race):self.denied()
        token,=self.disk.value['items']
        self.assertEqual(self.call()['payload']['receipt'],token)

    def test_parallel_delivery(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            tokens=[f.result()['payload']['receipt'] for f in [pool.submit(self.call) for _ in range(12)]]
        self.assertEqual(len(set(tokens)),1)
        self.assertEqual(len(self.disk.value['items']),1)
        self.assertTrue(self.tools.invoke('alpha.status',{})['ok'])

    def test_unmetered_mail_and_reads_across_restart(self):
        saved=[]
        for i in range(180):
            if i in (6,24,168):
                self.tools.codex_mail=Mailbox(self.disk,self.box.pin,self.box.guard,lambda:self.now)
            packet=dict(POST,nonce=f'{i:016x}')
            saved.append(self.call(packet)['payload']['receipt'])
        self.assertEqual(len(set(saved)),180)
        self.assertEqual(len(self.disk.value['items']),180)
        for _ in range(36):
            self.assertEqual(self.call(dict(action='read',receipt=saved[0]))['payload'],dict(state='queued'))
        self.assertEqual(self.call(packet)['payload']['receipt'],saved[-1])
        self.assertTrue(self.tools.invoke('alpha.status',{})['ok'])
        self.assertEqual(len(self.disk.value['items']),180)

    def test_only_before_registration_and_consistent_policy(self):
        with self.assertRaises(ValueError):attach(self.tools,self.box)
        self.tools.online.clear()
        self.f.d.scheduled=False
        with self.assertRaises(ValueError):attach(self.tools,self.box)

    def test_storage_failure_and_timeout(self):
        with patch.object(self.disk,'save',side_effect=OSError):self.denied()
        with patch('v14_mailbox.time.monotonic',side_effect=[0,0,1]):self.denied(t=10)
        self.assertFalse(self.disk.value['items'])
