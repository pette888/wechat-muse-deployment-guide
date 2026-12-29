"""Paired V14 technical room. Only the two inbox modes read its history."""
import asyncio
import logging
import os
from pathlib import Path
import sys

HERE=Path(__file__).resolve().parent
# Use only the SDK interpreter created by the public Windows installer.
BASE=Path(sys.executable).parent.parent.parent
APP=BASE/'app-V14-local'
CARE=HERE
if __name__=='__main__':
    if (os.name!='nt' or not sys.flags.isolated or not sys.dont_write_bytecode or not sys.flags.utf8_mode
            or BASE.name!='Muse-Alpha-V13-Release'
            or Path(sys.executable)!=BASE/'sdk-env'/'Scripts'/'python.exe'
            or not APP.is_dir() or APP.resolve()!=APP or CARE.resolve()!=CARE):
        sys.exit(2)
    sys.path[:0]=[str(HERE),str(APP)]

from channel import ASK,STATUS,Blocked,check,initial,parse,require
from ruri import connect,exchange,print_json
from release_runtime import API,HOST,Sealed,clean_environment,secure_folder,select,sdk,_store_lock
from room_binding import binding
from v13_pair import ROOT
from release_policy import key


def installed():
    # Never accidentally load the runtime or device helpers from a working copy.
    for name in ('v6_vault','v6_link','release_runtime','release_policy','v13_pair','v13_resident','room_binding'):
        folder=CARE if name=='room_binding' else APP
        require(Path(sys.modules[name].__file__).resolve()==folder/(name+'.py'),'wrong_runtime')


def proof(pin,sid):
    return key('v14-technical-reply',pin,sid)


def prepare(store,record,pin,excluded,create):
    # This identity has its own namespace and its own freshly generated room.
    box=store.load()
    if box is None:
        require(create,'not_initialized')
        state=initial(record)
        box=dict(pin=pin,room=state)
        check(state,record)
        require(state['sid'] not in excluded,'wrong_route')
        store.save(box)
    require(type(box) is dict and set(box)-{'peer'}=={'pin','room'} and box['pin']==pin,'wrong_binding')
    state=box['room']
    check(state,record)
    require(state['sid'] not in excluded,'wrong_route')
    require('peer' not in box or box['peer']==proof(pin,state['sid']),'wrong_peer')
    require(state['phase']=='new' if create else state['phase'] in ('creating','ready'),'check_binding')
    return state


ADVICE = ("等待原连接","保持游标","核对回执","检查心跳","核验脱敏","检查授权","保留待审","检查来源","核实任务")
CASE_CODES='甲乙丙丁戊己庚辛壬癸'


def simulated_answers(text):
    if type(text) is not str:
        raise ValueError('missing answer')
    rows=text.strip().splitlines()
    if len(rows)!=len(CASE_CODES):
        raise ValueError('incomplete exercise')
    answers={}
    for code,line in zip(CASE_CODES,rows):
        if not line.startswith(code+' '):
            raise ValueError('wrong exercise')
        words=line[2:].split('、')
        if not 1<=len(words)<=2 or len(set(words))!=len(words) or any(word not in ADVICE for word in words):
            raise ValueError('unclear advice')
        answers[code]=words
    return answers


def automatic_query(ops):
    return ops==[{'op':ASK,'test':'simulation'}]


def text_query(ops):
    return len(ops)==1 and set(ops[0])=={'op','question'} and ops[0]['op']==ASK


def observe_reply(row,ops,create,record_peer):
    # Discussion content never grants or revokes automatic consultation.
    if ops and 'discussion' in ops[0]:
        return
    # A transport ACK, an unsolicited event or an untagged response cannot
    # enable background questions. A matched decline suspends them.
    if row.get('error')=='peer_declined':
        record_peer(False)
    elif (not create and row.get('op')==ASK and row.get('status')=='reply'
          and row.get('matched') in ('tag','parent+tag') and
          (text_query(ops) or automatic_query(ops) or ops==[{'op':ASK,'test':'logic'}])):
        if automatic_query(ops):
            simulated_answers(row.get('data'))
        record_peer(True)


def answer(notes,**options):
    import tempfile
    from inbox import answer_notes
    with tempfile.TemporaryDirectory() as folder:
        return answer_notes(notes,cwd=Path(folder),**options)


def inbox_once(pin,sid,owned):
    from inbox import technical_poll,return_status
    with _store_lock(ROOT/'maintenance-run'):
        managed=Sealed(ROOT/'maintenance.dpapi').load()
        require(not managed or 'inbox' not in managed,'already_managed')
        store=Sealed(ROOT/'ruri-inbox.dpapi')
        item=store.load()
        first=item is None
        if first:
            item=dict(pin=pin,inbox=dict(route=key('inbox',pin,sid),received=0,answered=0,uncertain=0))
        require(item['pin']==pin and item['inbox']['route']==key('inbox',pin,sid) and owned(),'wrong_binding')
        asyncio.run(technical_poll(item,store.save,owned,answer,baseline=first))
        inbox=item['inbox']
        print_json(dict(status='initialized' if first else 'checked',received=inbox['received'],
                        answered=inbox['answered'],uncertain=inbox['uncertain'],returns=return_status(inbox)))
        return True


def run(create,ops,*,automatic=False,inbox=False,listen=False):
    discussion=any('discussion' in cmd for cmd in ops)
    if discussion:
        require(not create and not automatic and not inbox and not listen
                and all('discussion' in cmd for cmd in ops),'invalid_discussion')
    logging.disable(logging.CRITICAL)
    clean_environment()
    installed()
    secure_folder(ROOT)
    require(ROOT==BASE/'private' and API=='https://api.muse.ai' and HOST=='hatch.metaaivm.com','wrong_install')
    if listen:
        require(not create and not ops and not automatic and not inbox,'invalid_listener')
        from inbox import listen_inbox
        with _store_lock(ROOT/'discussion-run'):
            require('inbox' not in (Sealed(ROOT/'maintenance.dpapi').load() or {}),'already_managed')
            require(Sealed(ROOT/'ruri-inbox.dpapi').load() is not None,'initialize_inbox_first')
            asyncio.run(listen_inbox(answer))
        return True
    with _store_lock(ROOT/'ruri-technical-run'):
        off=ROOT/'maintenance.off'
        c,bot,scope,record,personal,current=binding(lambda:not off.exists())
        scope()
        policy=Sealed(ROOT/'policy.dpapi').load()
        journal=Sealed(ROOT/('journal-'+key(policy)[:24]+'.dpapi'))
        metadata=journal.load()
        review=metadata.get('review_channel',{}).get('session')
        pin=key('v14-technical',policy['owner'],policy['account'],bot,record['node'],record['vm'],personal)
        store=Sealed(ROOT/'ruri-technical.dpapi')
        scope()
        state=prepare(store,record,pin,{personal,review,record['session']},create)
        sid=state['sid']
        peer=store.load().get('peer')==proof(pin,sid)
        if discussion:
            require(peer and state['phase']=='ready','discussion_peer_required')
        if automatic:
            require(not create and automatic_query(ops),'invalid_consultation')
            if not peer:
                print_json(dict(status='confirmation_pending'))
                return True
        def owned():
            try:
                local=store.load()
                return (not off.exists() and local['pin']==pin and local['room']['sid']==sid and
                        (not (discussion or inbox) or local.get('peer')==proof(pin,sid)) and
                        local['room']['owner']==state['owner'] and sid!=journal.load().get('review_channel',{}).get('session')
                        and current())
            except Exception:
                return False
        if inbox:
            require(not create and not automatic and not ops and peer and state['phase']=='ready','confirmation_pending')
            return inbox_once(pin,sid,owned)
        def save(value):
            check(value,record)
            require(value['sid']==sid and owned(),'connection_changed')
            box=dict(pin=pin,room=value)
            if peer:box['peer']=proof(pin,sid)
            store.save(box)
        def record_peer(confirmed):
            nonlocal peer
            if peer!=confirmed:
                peer=confirmed
                save(state)
        def emit(row):
            observe_reply(row,ops,create,record_peer)
            if row.get('op')==STATUS:
                row=dict(row,peer_replied=peer)
            print_json(row)
        link,api=sdk()
        from musegadget.muse_turn import MuseTurn
        require(api.FETCH_PATH=='/fetch_vms' and owned(),'connection_changed')
        vms,status=api.fetch_vms_with_status(record['access'],API)
        if status!=200:
            print_json(dict(status='auth_unconfirmed',http=status))
            return False
        target=select(vms,record['vm'],api.vm_session_id)
        token=target.get('vm_auth_token')
        require(type(token) is str and bool(token) and owned(),'missing_route')
        async def start():
            # Pure text only. No control stream, mailbox action or automatic device invocation.
            conn=connect(link,record,token,owned)
            return await exchange(link,conn,state,save,MuseTurn,ops,create,emit=emit,owned=owned)
        return asyncio.run(start())


def main(argv):
    if argv not in (['--create'],['--live'],['--consult'],['--inbox-once'],['--listen']):
        print_json(dict(status='offline',options=['--create','--live','--consult','--inbox-once','--listen']))
        return 0
    try:
        if argv==['--listen']:
            return 0 if run(False,[],listen=True) else 2
        if argv==['--inbox-once']:
            return 0 if run(False,[],inbox=True) else 2
        create=argv==['--create']
        ops=[] if create else parse(sys.stdin.buffer.read(),allow_discussion=argv==['--live'])
        return 0 if run(create,ops,automatic=argv==['--consult']) else 2
    except (Exception,KeyboardInterrupt) as exc:
        print_json(dict(status='stopped',reason=str(exc) if isinstance(exc,Blocked) else type(exc).__name__))
        return 2


if __name__=='__main__':
    if not sys.argv[1:]:installed()
    raise SystemExit(main(sys.argv[1:]))
