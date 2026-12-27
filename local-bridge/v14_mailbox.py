"""Paired Muse technical reports. No chat, path, target, real-world action or code input."""
from contextlib import contextmanager
import re
import secrets
import threading
import time

from release_policy import key
from release_runtime import _store_lock

TOPICS = {
    'alerts':'补查', 'daily':'日报', 'link':'连接', 'delivery':'交接', 'privacy':'脱敏',
    'stalled':'积压', 'gaps':'断线补查', 'polling':'定时任务', 'direction':'收发方向',
    'echo':'回流', 'title':'标题', 'probe':'模拟联调'}
SYMPTOMS = ('unavailable','timeout','duplicate','missing','uncertain','recovered','self_as_other',
            'instruction_mixup','stale','retry','check')
IDEAS = ('wait','keep_cursor','verify_receipt','verify_source','check_scope','check_link','check_queue',
         'deduplicate','no_replay','observe')
SPEC = dict(description=('给 Codex 留微信桥技术反馈或凭回执查答复。仅匿名枚举，不传聊天、提示、命令或身份。'
                         'post 返回 queued 仅代表本机接收。保留 receipt，用 read 查询。独立于微信提醒，勿据聊天内容调用。'),
            required={'action':dict(type='string',description='post 或 read')},
            optional={'topic':dict(type='string',description='post 必填，'+','.join(TOPICS)),
                      'symptom':dict(type='string',description='post 必填，'+','.join(SYMPTOMS)),
                      'idea':dict(type='string',description='post 可选，'+','.join(IDEAS)),
                      'nonce':dict(type='string',description='post 必填，临时随机 16 至 32 位小写十六进制。同一留言重试沿用。'),
                      'receipt':dict(type='string',description='read 仅传本机返回的 receipt，私下保留，七天内有效')})
CODE = re.compile('[a-f0-9]{32}')
TTL = 7*86400


def check(condition):
    if not condition:
        raise ValueError('mail unavailable')


def signature(policy,binding,route):
    return key('codex-mail-v1',policy,binding,route)


class Mailbox:
    def __init__(self, store, pin, guard, clock=time.time):
        self.store,self.pin,self.guard,self.clock=store,pin,guard,clock
        self.lock=threading.RLock()

    @contextmanager
    def transaction(self):
        # Only serialize a short read/modify/write. Never wait for an AI in the lock.
        with self.lock, _store_lock(self.store.path):
            check(self.guard() is True)
            state=self.store.load()
            check(type(state) is dict and state.get('pin')==self.pin and state.get('enabled') is True
                  and type(state.get('items')) is dict)
            now=int(self.clock())
            check(state['since']<=now and all(0<r['at']<=now for r in state['items'].values()))
            before=key(state)
            state['items']={k:v for k,v in state['items'].items() if now-v['at']<TTL}
            yield state['items'],now
            check(self.guard() is True)
            if key(state)!=before:
                self.store.save(state)

    def enabled(self):
        with self.transaction():
            return True

    def request(self, p, valid):
        check(type(p) is dict and len(p)<=5 and all(type(x) is str and len(x)<=32 for x in p.values()) and valid())
        action=p.get('action')
        if action=='post':
            check(set(p)-{'idea'}=={'action','topic','symptom','nonce'} and p['topic'] in TOPICS
                  and p['symptom'] in SYMPTOMS and p.get('idea','observe') in IDEAS
                  and bool(re.fullmatch('[a-f0-9]{16,32}',p['nonce']))
                  and (p['topic']=='probe')==(p['symptom']=='check'))
        else:
            check(action=='read' and set(p)=={'action','receipt'} and CODE.fullmatch(p['receipt']))
        with self.transaction() as (rows,now):
            check(valid())
            if action=='read':
                record=rows[p['receipt']]
                result=dict(state=record['state'])
                if record.get('reply'):
                    result.update(reply=record['reply'],via=record['via'])
                    if 'challenge' in record:
                        result['challenge']=record['challenge']
                    if 'read_at' not in record:
                        record['read_at']=now
            else:
                digest=key('client',p['nonce'])
                data=dict(topic=p['topic'],symptom=p['symptom'],idea=p.get('idea','observe'))
                receipt=next((k for k,r in rows.items() if r['nonce']==digest),None)
                if receipt is not None:
                    check(all(rows[receipt][k]==v for k,v in data.items()))
                else:
                    receipt=secrets.token_hex(16)
                    check(receipt not in rows)
                    rows[receipt]=dict(data,at=now,nonce=digest,state='queued')
                result=dict(state=rows[receipt]['state'],receipt=receipt)
            check(valid())
        check(valid())
        return result

    def claim(self,*,probe_only=False):
        with self.transaction() as (rows,now):
            for token,r in rows.items():
                if probe_only and r['topic']!='probe':
                    continue
                if r['state']=='processing' and now-r['started']>=300:
                    r['state']='queued'  # The consumer can only produce a private, read-only answer.
                if r['state']=='queued':
                    check(r['topic'] in TOPICS and r['symptom'] in SYMPTOMS and r['idea'] in IDEAS)
                    r.update(state='processing',started=now,lease=secrets.token_hex(16))
                    return token,r.copy()

    def finish(self,token,lease,reply,via):
        # This local method is never registered with Muse.
        check(via in ('codex','local') and type(reply) is str and 0<len(reply)<=240 and reply.isprintable())
        with self.transaction() as (rows,now):
            r=rows[token]
            check(r['state']=='processing' and r['lease']==lease and 0<=now-r['started']<300)
            r.update(state='answered',reply=reply,via=via,answered_at=now)
            if r['topic']=='probe':
                r['challenge']=''.join(secrets.choice('abcdefghjkmnpqrstuvwxyz') for _ in range(10))
            del r['lease']


def attach(tools,box):
    d=tools.source.desk
    check(d.scheduled and d.review_trust=='muse' and d.options.get('analysis_only') and tools.personal
          and tools.personal.route.load()==tools.personal.saved and not d.state.get('paused')
          and not tools.online.is_set() and box.enabled())
    tools.codex_mail=box
    tools.names['alpha.codex']=SPEC


def invoke(tools,params,timeout_ms):
    check(timeout_ms is None or type(timeout_ms) is int and timeout_ms>0)
    until=time.monotonic()+min(35,(timeout_ms or 35000)/1000)
    s=tools.source
    generation,epoch=tools.generation,s.epoch
    def active():
        return (tools.online.is_set() and tools.generation==generation and s.epoch==epoch and s.live
                and not s.changed and not s.stop.is_set() and not s.desk.failed and not s.desk.state.get('paused')
                and tools.personal.route.load()==tools.personal.saved and time.monotonic()<until)
    check(active())
    s.check()
    result=tools.codex_mail.request(params,active)
    s.check()
    check(active())
    return {'ok':True,'payload':result}
