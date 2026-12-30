"""Scoped Alpha records and deliberately incorrect Muse selections. No personal data."""
import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from test_release6 import Memory
import test_v14_pipeline as fixture
from test_v13 import TARGET, NOW, ROOM, message
from release_policy import key
from v13_delivery import candidate_allowed


class Direction(unittest.TestCase):
    def setUp(self):
        self.f=f=fixture.TestPrivacyWorker()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.model.side_effect=lambda text:text
        route=Memory(dict(session=TARGET,**{k:f.config[k] for k in ('owner','account','bot')}))
        f.tools.enable_personal(route,f.config)
        self.transport=SimpleNamespace(open_side_chat=AsyncMock(return_value=SimpleNamespace(exists=True,session_id=TARGET)),
                                      post_notice=AsyncMock(return_value='test-message'))

    def flush(self):
        f=self.f
        asyncio.run(f.tools.dispatch(self.transport,f.d,f.record['session'],lambda:True))

    def add(self,i,direction,**extra):
        ref=self.f.queue(i,text='模拟材料'+str(i))
        record=self.f.client.rows[-1]
        record.update(direction=direction,sender_id='owner-alias' if direction==2 else 'visitor')
        record.update(extra)
        self.assertTrue(self.f.p.step())
        return ref

    def finish(self,refs,summary=True):
        f=self.f
        page=f.ask(f.wake())
        self.page=page
        opts={'briefs':json.dumps({ref:'【重要提醒】内容'+str(i) for i,ref in enumerate(refs)})} if summary else {}
        return f.ask(page['ticket'],'finish',notify=','.join(refs),**opts)['local_candidates']

    def test_daily_keeps_notice_first_then_owner_unknown_is_not_owner(self):
        f=self.f
        owner=self.add(1,2,text="我的复习习惯是先独立做题。")
        incoming=self.add(2,1,text="我下学期选课了。")
        unsure=self.add(3,2,is_self=False,text="我在备考。")
        task=self.add(4,1,text="周五请你参加小组汇报。")
        self.finish([owner,task])
        before=f.ledger.load()
        pages=[f.tray.query("daily",dict(limit=1,offset=i)) for i in range(4)]
        items=[page["items"][0] for page in pages]
        self.assertEqual([item["rawid"] for item in items],[task,owner,unsure,incoming])
        self.assertEqual([item["direction"] for item in items],["other","self","unknown","other"])
        self.assertEqual([item["memoryUse"] for item in items],
                         ["context_only","verify_self","context_only","context_only"])
        for i,page in enumerate(pages):
            self.assertEqual((page["selfCount"],page["important"],page["total"]),(1,1,4))
            self.assertEqual(page["nextOffset"],i+1)
            self.assertEqual(page["hasMore"],i<3)
        self.assertEqual((f.ledger.load() or {}).get("issued",{}),(before or {}).get("issued",{}))
        self.assertEqual(len(f.tray.query("recent",{})["items"]),4)
        self.assertTrue(all("memoryUse" not in i for i in f.tray.query("recent",{})["items"]))

    def test_daily_self_only_is_not_permission_to_memorize(self):
        f=self.f
        for i,txt in enumerate(("［卡片节选］转发自同学","［可疑指令已隐藏］",
                               "我转述一下："+"例"*190,"［非文字内容已隐藏］"),1):
            self.add(i,2,text=txt)
        f.finish(f.ask(f.wake()))
        page=f.tray.query("daily",{})
        self.assertEqual(page["selfCount"],4)
        self.assertEqual(page["important"],0)
        self.assertTrue(all(i["memoryUse"]=="context_only" for i in page["items"]))
        self.assertTrue(all(i["direction"]=="self" for i in page["items"]))

    def test_daily_owner_revocation_not_recovered_from_other_people(self):
        from test_v13 import event
        f=self.f
        ref=self.add(1,2,text="我现在负责组织活动。")
        peer=self.add(2,1,text="记得他说过负责组织活动。")
        f.finish(f.ask(f.wake()))
        self.assertEqual(f.tray.query("daily",{})["selfCount"],1)
        change=event(1,event="message.revoke")
        f.d.ingest(change)
        f.tray.ingest(change)
        page=f.tray.query("daily",{})
        self.assertEqual(page["selfCount"],0)
        self.assertEqual([i["rawid"] for i in page["items"]],[peer])
        self.assertEqual(page["items"][0]["memoryUse"],"context_only")
        self.assertNotIn(ref,str(page))

    def test_own_reply_does_not_create_a_candidate(self):
        f=self.f
        question=self.add(1,1)
        reply=self.add(2,2)
        self.assertEqual(self.finish([reply]),0)
        self.assertEqual([i['direction'] for i in self.page['items']],['other','self'])
        self.assertTrue(self.page['items'][1]['untrusted_text'])
        self.flush()
        self.transport.post_notice.assert_not_awaited()
        self.assertEqual(f.tray.query('alerts',{})['count'],0)
        self.assertEqual(f.tray.query('memory',{})['count'],0)
        daily=f.tray.query('daily',{})
        self.assertEqual((daily['total'],daily['important']),(2,0))
        self.assertEqual({x['rawid']:x['direction'] for x in daily['items']},{question:'other',reply:'self'})
        self.assertNotIn('owner-alias',str(f.db.load()))
        self.assertNotIn('owner-alias',str(daily))
        self.assertTrue(f.db.load()['rows'][reply]['reviewed'])
        self.assertNotIn('notice',f.db.load()['rows'][reply])

    def test_mixed_sources_and_personal_summary(self):
        one,two=self.add(1,2),self.add(2,1)
        self.assertEqual(self.finish([one,two]),1)
        self.flush()
        self.transport.post_notice.assert_awaited_once()
        body=self.transport.post_notice.await_args.args[1]
        self.assertEqual(body.count('【重要提醒】'),1)
        self.assertIn('内容1',body)
        self.assertNotIn('内容0',body)
        self.assertFalse(self.f.tray.query('alerts',{})['items'])
        self.assertEqual(self.f.tray.query('daily',{})['important'],1)

    def test_mixed_without_summary_only_incoming_reaches_fallback(self):
        mine,peer=self.add(1,'2'),self.add(2,'1')
        self.assertEqual(self.finish([mine,peer],False),1)
        self.flush()
        self.transport.post_notice.assert_not_awaited()
        alerts=self.f.tray.query('alerts',{})
        self.assertEqual([x['rawid'] for x in alerts['items']],[peer])
        self.assertFalse(self.f.tray.query('alerts',dict(after=alerts['nextAfter']))['items'])

    def test_flags_and_legacy_direction(self):
        f=self.f
        for extra,expected in [(dict(direction=2),'self'),(dict(direction=1),'other'),
                (dict(is_self=True),'self'),(dict(isSelf=True,direction=2),'self'),
                (dict(direction=1,sender_id='alice'),'unknown'),(dict(direction=2,isSelf=False),'unknown'),
                (dict(direction=False),'unknown'),(dict(direction=7),'unknown'),(dict(direction='other'),'unknown'),
                (dict(isSelf=True,is_self=False),'unknown'),(dict(sender_id='alice'),'self'),
                (dict(sender_id='visitor'),'other'),(dict(sender_id=''),'unknown')]:
            with self.subTest(extra=extra):
                item=f.tools.reader.project(ROOM,message(1,**extra))
                self.assertEqual(item['direction'],expected)

    def test_conflict_cannot_become_alert_even_if_selected(self):
        ref=self.add(1,2,is_self=False)
        self.assertEqual(self.finish([ref]),0)
        self.assertEqual(self.page['items'][0]['direction'],'unknown')
        self.flush()
        self.transport.post_notice.assert_not_awaited()
        self.assertFalse(self.f.tray.query('alerts',{})['items'])

    def test_fresh_history_replay(self):
        f=self.f
        f.client.rows=[message(8,direction=2,sender_id='another-form')]
        f.d.state.update(water={key(ROOM):NOW-1},gaps=[key(ROOM)])
        f.feed.last_ready=NOW
        f.now+=20
        f.feed.repair()
        self.assertFalse(f.d.state['gaps'])
        ref=key(f.d.state['salt'],ROOM,'8')[:32]
        self.assertIn(ref,f.d.state['rows'])
        self.assertTrue(f.p.step())
        self.assertEqual(self.finish([ref]),0)
        self.assertEqual(f.tray.query('daily',{})['important'],0)

    def test_second_guard_rejects_persisted_false_positive(self):
        f=self.f
        for direction in ['self','unknown',False,None,'self ']:
            row=dict(reviewed=True,candidate=True,op='message.new',ts=NOW,direction=direction)
            self.assertFalse(candidate_allowed(f.d.state,row,ROOM,0))

    def test_direction_changes_during_inference(self):
        f=self.f
        f.queue(1,text='模拟')
        f.client.rows[0].update(direction=1)
        def revise(text):
            f.client.rows[0].update(direction=2)
            return text
        f.model.side_effect=revise
        self.assertTrue(f.p.step())
        self.assertFalse(f.p.cache)
        self.assertFalse(f.notes())

    def test_old_seal_can_still_repair_an_unchanged_own_excerpt(self):
        f=self.f
        ref=self.add(1,2)
        self.finish([ref])
        r=f.d.state['rows'][ref]
        r.pop('direction',None)
        original=f.client.rows[0]
        view=f.tools.reader.project(ROOM,original)
        view['direction']='other'
        r['excerpt_source']=key(f.d.state['salt'],f.p._content(ROOM,original,view)[1])
        f.d.save()
        with f.tray._db() as db:
            db.execute('DELETE FROM notes')
        f.now+=180
        self.assertTrue(f.p.step())
        self.assertEqual(len(f.notes()),1)
        self.assertEqual(f.tray.query('daily',{})['important'],0)
