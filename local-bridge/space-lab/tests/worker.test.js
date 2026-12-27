// Execute from a local SDK sandbox ONLY. No process API enters the Space bundle.
const test=require('node:test'),assert=require('node:assert/strict');
const {spawnSync}=require('node:child_process');
const path=require('node:path');
const {host}=require('./harness');
const [python,fixture]=[process.env.LAB_PY,process.env.LAB_V61];
if(!python||!fixture)throw Error('Specify the isolated SDK and the V6.1 source copy');
for(const mode of ['done','cancelled','ignored'])test('SDK isolated worker '+mode,async t=>{
  const h=host();t.after(h.close);
  assert.equal((await h.run({kind:'probe'})).result,'waiting');
  const ticket=h.tasks[0];
  const proc=spawnSync(python,['-I','-B','-X','utf8',path.join(__dirname,'isolated_sdk.py'),fixture],
    {encoding:'utf8',timeout:12000,input:JSON.stringify({request:ticket.request,mode})});
  assert.equal(proc.status,0,proc.stderr);
  const result=JSON.parse(proc.stdout.trim().split('\n').at(-1));
  assert.deepEqual(result,{request:ticket.request,state:mode,blocked:0});
  assert.deepEqual(await h.complete(ticket),{ok:true});
  assert.equal((await h.view()).result,'verified');
  // The SDK test's separate fixture must not alter even the Space's own simulated items.
  assert.equal((await h.view()).snapshot.a1,'pending');
});
