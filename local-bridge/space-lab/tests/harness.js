// Node 24, isolated from Muse. Only the host RPC and task lifecycle are stubbed.
const {DatabaseSync}=require('node:sqlite');
const fs=require('node:fs'),path=require('node:path'), esbuild=require('esbuild');
const root=path.resolve(__dirname,'..');
function compile(filename){
  const code=fs.readFileSync(path.join(root,'server/src',filename),'utf8');
  const js=esbuild.transformSync(code,{loader:'ts',format:'cjs'}).code;
  const m={exports:{}};
  new Function('module','exports','require',js)(m,m.exports,name=>{
    if(name==='@hatch/space-sdk')return {defineAction:v=>v,z:require('zod').z};
    if(name==='./schema')return compile('schema.ts');
    if(!['drizzle-orm','drizzle-orm/sqlite-core'].includes(name))throw Error('module denied');
    return require(name);
  });
  return m.exports;
}
const {Actions}=compile('actions.ts');
const {SQLiteSyncDialect,BaseSQLiteDatabase}=require('drizzle-orm/sqlite-core');
const {BetterSQLiteSession}=require(path.resolve(path.dirname(require.resolve('drizzle-orm/better-sqlite3')),'session.cjs'));
function host(filename=':memory:'){
  const sql=new DatabaseSync(filename);
  sql.exec('CREATE TABLE IF NOT EXISTS ruri_lab_v1 (id INTEGER PRIMARY KEY, revision INTEGER NOT NULL, body TEXT NOT NULL)');
  const dialect=new SQLiteSyncDialect();
  const adapter={prepare(query){
    const stmt=sql.prepare(query);
    return {all:(...args)=>stmt.all(...args),get:(...args)=>stmt.get(...args),
      run:(...args)=>stmt.run(...args),raw(){stmt.setReturnArrays(true);return stmt;}};
  }};
  const db=new BaseSQLiteDatabase('sync',dialect,new BetterSQLiteSession(adapter,dialect),undefined);
  const tasks=[];
  const ctx={db:()=>db,agent:{async spawnTask(msg,opts){
    if(opts.expectsAction!=='labFinish')throw Error('unexpected action');
    tasks.push(JSON.parse(msg.match(/\{[^\n]+\}/)[0]));
    return {ok:true};
  }}};
  const call=async(name,args={})=>{
    const a=Actions[name];
    if(!Object.hasOwn(Actions,name))throw Error('forbidden');
    return a.response.parse(await a.handler(ctx,a.request.parse(args)));
  };
  const view=()=>call('labView');
  const run=async(op,fault='normal',revision,request=crypto.randomUUID())=>
    call('labRun',{op,fault,request,revision:revision??(await view()).revision});
  const complete=async(a=tasks.at(-1))=>{
    const receipt=await call('labDevice',a);
    if(!receipt.ok)throw Error('mock rejected');
    return call('labFinish',{...a,receipt:receipt.receipt,capability:'unknown'});
  };
  return {call,view,run,complete,ctx,tasks,close:()=>sql.close()};
}
module.exports={host,root};
