const test=require('node:test'), assert=require('node:assert/strict');
const {mkdtempSync,rmSync}=require('node:fs'),path=require('node:path');
const {host}=require('./harness');
const fresh=t=>{const h=host();t.after(h.close);return h;};
const probe={kind:'probe'}, refresh={kind:'refresh'},reset={kind:'reset'};
const mark={kind:'mark',ref:'a1',mode:'done'};
for(const mode of ['done','ignored','cancelled'])test('mark '+mode,async t=>{
  const h=fresh(t);
  assert.equal((await h.run({...mark,mode})).snapshot.a1,mode);
  assert.equal((await h.run(refresh)).snapshot.a1,mode);
  assert.equal((await h.run(reset)).snapshot.a1,'pending');
  assert.equal(h.tasks.length,0);
});
for(const [fault,expected] of [['denied','denied'],['wrong','wrong'],['offline','offline'],['loss','unknown']])
test('fault '+fault,async t=>{
  const h=fresh(t),v=await h.run(mark,fault);
  assert.equal(v.result,expected);assert.equal(v.snapshot.a1,'pending');
  assert.equal((await h.run(refresh)).snapshot.a1,fault==='loss'?'done':'pending');
  assert.equal(h.tasks.length,0);
});
test('no free-form inputs',async t=>{
  const h=fresh(t);
  for(const bad of [{...mark,mode:'delete'},{...probe,body:'untrusted'}, {...mark,ref:'fake'},
    {...mark,url:'https://invalid.example'},{kind:'invoke'},{...probe,device:'live'}])await assert.rejects(h.run(bad));
  await assert.rejects(h.call('labView',{access:true}));
  await assert.rejects(h.run(probe,'broken'));
  await assert.rejects(h.call('alpha.mark',mark));
  assert.equal(h.tasks.length,0);assert.equal((await h.view()).revision,0);
});
test('same click replay, concurrent writes and stale tabs',async t=>{
  const h=fresh(t),request=crypto.randomUUID();
  await h.view();
  const results=await Promise.all(Array.from({length:24},()=>h.run(mark,'normal',0,request)));
  assert.equal(results.filter(x=>x.result==='changed').length,1);
  assert.equal((await h.run(mark,'normal',0,request)).revision,1);
  assert.equal((await h.run(reset,'normal',0)).result,'stale');
  assert.equal((await h.view()).snapshot.a1,'done');
});
test('probe receives only one callback and no public challenge',async t=>{
  const h=fresh(t);
  await h.view();
  await Promise.all(Array.from({length:12},()=>h.run(probe,'normal',0)));
  assert.equal(h.tasks.length,1);
  assert.equal((await h.run(reset)).result,'busy');
  const a=h.tasks[0];
  assert.equal(JSON.stringify(await h.view()).includes(a.ticket),false);
  assert.equal((await h.call('labDevice',{...a,ticket:crypto.randomUUID()})).ok,false);
  const replies=await Promise.all([h.call('labDevice',a),h.call('labDevice',a)]);
  assert.equal(replies.filter(x=>x.ok).length,1);
  const receipt=replies.find(x=>x.ok).receipt;
  const ack={...a,receipt,capability:'visible'};
  assert.equal((await h.view()).result,'issued');
  assert.equal(JSON.stringify(await h.view()).includes(receipt),false);
  for(const k of ['request','receipt','ticket'])assert.equal((await h.call('labFinish',{...ack,[k]:crypto.randomUUID()})).ok,false);
  await assert.rejects(h.call('labFinish',{...ack,extra:true}));
  assert.equal((await h.call('labFinish',ack)).ok,true);
  const v=await h.view();
  assert.equal(v.result,'verified');assert.equal(v.proof,receipt.slice(-8));
  assert.equal((await h.call('labFinish',ack)).ok,false);
});
test('no agent, refusal, network ambiguity, timeout, late ack',async t=>{
  const h=fresh(t),agent=h.ctx.agent;
  h.ctx.agent=null;assert.equal((await h.run(probe)).result,'unavailable');
  h.ctx.agent={spawnTask:async()=>({ok:false})};
  assert.equal((await h.run(probe)).result,'unavailable');
  h.ctx.agent={spawnTask:async(...a)=>{await agent.spawnTask(...a);throw Error('transport');}};
  assert.equal((await h.run(probe)).result,'waiting');
  const a=h.tasks[0],receipt=(await h.call('labDevice',a)).receipt;
  const now=Date.now();
  t.mock.method(Date,'now',()=>now+121000);
  assert.equal((await h.view()).result,'expired');
  assert.equal((await h.call('labFinish',{...a,receipt,capability:'unknown'})).ok,false);
  assert.equal(h.tasks.length,1);
});
test('callback before spawnTask returns',async t=>{
  const h=fresh(t),spawn=h.ctx.agent.spawnTask;
  h.ctx.agent.spawnTask=async(...a)=>{await spawn(...a);await h.complete();return {ok:true};};
  assert.equal((await h.run(probe)).result,'verified');
});
test('no auto retry or quota reset',async t=>{
  const h=fresh(t);
  assert.equal((await h.run(probe,'offline')).result,'denied');
  for(let i=0;i<3;i++){
    await h.run(probe);await h.complete();await h.run(reset);
  }
  assert.equal((await h.run(probe)).result,'limit');assert.equal(h.tasks.length,3);
});
test('SQL persistence across close, reconnect and worker return',async t=>{
  const dir=mkdtempSync(path.join(require('node:os').tmpdir(),'space-lab-'));
  const file=path.join(dir,'demo.sqlite');
  t.after(()=>rmSync(file));t.after(()=>require('node:fs').rmdirSync(dir));
  let h=host(file);
  await h.run(mark);await h.run(probe);
  const a=h.tasks[0];h.close();h=host(file);
  try{assert.equal((await h.view()).snapshot.a1,'done');await h.complete(a);
    assert.equal((await h.view()).result,'verified');}finally{h.close();}
});
test('cannot cross two spaces, even while both are waiting',async t=>{
  const a=fresh(t),b=fresh(t);
  await Promise.all([a.run(probe),b.run(probe)]);
  assert.equal((await b.call('labDevice',a.tasks[0])).ok,false);
  const r=await a.call('labDevice',a.tasks[0]);
  assert.equal((await b.call('labFinish',{...a.tasks[0],receipt:r.receipt,capability:'unknown'})).ok,false);
  assert.equal((await b.view()).result,'waiting');
});
test('polling only reads and does not spawn or consume a ticket',async t=>{
  const h=fresh(t);const original=await h.run(probe);
  for(let n=0;n<50;n++)assert.deepEqual(await h.view(),original);
  assert.equal(h.tasks.length,1);
  assert.ok((await h.complete()).ok);
});
