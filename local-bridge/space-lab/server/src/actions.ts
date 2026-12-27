import { defineAction, z, type ActionsModule, type Ctx } from "@hatch/space-sdk";
import { and, eq } from "drizzle-orm";
import * as schema from "./schema";

const { lab } = schema;
const id = z.string().uuid();
const ref = z.enum(["a1","b2","c3"]);
const mode = z.enum(["done","ignored","cancelled"]);
const state = z.enum(["pending","done","ignored","cancelled"]);
const fault = z.enum(["normal","offline","wrong","loss","denied"]);
const op = z.discriminatedUnion("kind", [
  z.object({kind:z.literal("refresh")}).strict(),
  z.object({kind:z.literal("mark"),ref,mode}).strict(),
  z.object({kind:z.literal("reset")}).strict(),
  z.object({kind:z.literal("probe")}).strict(),
]);
const command = z.object({ revision:z.number().int().nonnegative(), request:id, op, fault }).strict();
const rows = z.object({a1:state,b2:state,c3:state}).strict();
const status = z.enum(["ready","synced","changed","offline","wrong","unknown","denied",
  "waiting","issued","verified","unavailable","stale","busy","limit","expired"]);
const verdict = z.enum(["visible","absent","unknown"]);
const view = z.object({ revision:z.number(), snapshot:rows, synced:z.number(), result:status,
  proof:z.string(), deadline:z.number(), quota:z.number(), capability:verdict, ageMs:z.number() });
const answer = z.object({ok:z.boolean()});
type Job = {request:string; ticket:string; receipt:string; started:number; until:number};
type Data = {snapshot:z.infer<typeof rows>; device:z.infer<typeof rows>; synced:number;
  result:z.infer<typeof status>; last:string; job:Job|null; probes:number;
  proof:string; capability:z.infer<typeof verdict>; elapsed:number};
type Stored = {revision:number; data:Data};
const initial = ():Data => ({
  snapshot:{a1:"pending",b2:"pending",c3:"pending"},
  device:{a1:"pending",b2:"pending",c3:"pending"},
  synced:Date.now(), result:"ready",last:"",job:null,probes:0,
  proof:"",capability:"unknown",elapsed:0,
});
function publicView(s:Stored,result=s.data.result) {
  const d=s.data;
  return view.parse({revision:s.revision,snapshot:d.snapshot,synced:d.synced,result,
    proof:d.proof,deadline:d.job?.until??0,quota:3-d.probes,capability:d.capability,ageMs:d.elapsed});
}
async function load(ctx:Ctx):Promise<Stored> {
  const db=ctx.db<typeof schema>();
  const read=async()=> (await db.select().from(lab).where(eq(lab.id,1)).limit(1))[0];
  let row=await read();
  if(!row){
    await db.insert(lab).values({id:1,revision:0,body:JSON.stringify(initial())}).onConflictDoNothing();
    row=await read();
  }
  if(!row) throw new Error("lab missing");
  return {revision:row.revision,data:JSON.parse(row.body) as Data};
}
// Conditional write. A stale tab, a duplicate submit or a late callback cannot
// overwrite a newer decision. No transaction spans a call to the worker.
async function save(ctx:Ctx,s:Stored) {
  const updated=await ctx.db<typeof schema>().update(lab)
    .set({revision:s.revision+1,body:JSON.stringify(s.data)})
    .where(and(eq(lab.id,1),eq(lab.revision,s.revision))).returning({id:lab.id});
  if(!updated.length) return false;
  s.revision++;
  return true;
}
async function current(ctx:Ctx){
  const s=await load(ctx);
  if(s.data.job && Date.now()>=s.data.job.until){
    s.data.result="expired";
    s.data.job=null;
    if(!await save(ctx,s)) return load(ctx);
  }
  return s;
}
function simulate(d:Data,c:z.infer<typeof command>){
  if(c.op.kind==="reset"){
    const probes=d.probes;
    Object.assign(d,initial(),{probes});
    return;
  }
  if(c.fault==="offline"){ d.result="offline"; return; }
  if(c.fault==="denied"){ d.result="denied"; return; }
  if(c.op.kind==="mark"){
    const {ref:key,mode:next}=c.op;
    if(d.device[key]!=="pending" || d.snapshot[key]!=="pending"){
      d.result="stale";return;
    }
    // A lost acknowledgement can follow an actual change on the simulated device.
    if(c.fault!=="wrong") d.device[key]=next;
    if(c.fault==="loss"){ d.result="unknown"; return; }
    const reply={ref:c.fault==="wrong"?"other":key,state:d.device[key]};
    if(reply.ref!==key || reply.state!==next){d.result="wrong";return;}
    d.snapshot[key]=reply.state;
    d.result="changed";
  }else{
    if(c.fault==="wrong"){d.result="wrong";return;}
    if(c.fault==="loss"){d.result="unknown";return;}
    d.snapshot={...d.device};
    d.synced=Date.now();
    d.result="synced";
  }
}
const ticket = z.object({request:id,ticket:id}).strict();
const finish = ticket.extend({receipt:id, capability:verdict}).strict();
function matches(d:Data,a:z.infer<typeof ticket>) {
  return d.job && d.job.request===a.request && d.job.ticket===a.ticket && d.job.until>Date.now();
}
export const Actions = {
  labView:defineAction({
    description:"仅返回隔离演示快照，不启动任务。",
    request:z.object({}).strict(),response:view,
    async handler(ctx){return publicView(await current(ctx));}
  }),
  labRun:defineAction({
    description:"仅由本人点选的页面调用。仅 probe 会产生一个隔离验证任务。后台任务禁止调用。",
    request:command,response:view,
    async handler(ctx,args){
      const s=await current(ctx), d=s.data;
      if(args.request===d.last) return publicView(s);
      if(s.revision!==args.revision) return publicView(s,"stale");
      if(d.job) return publicView(s,"busy");
      if(args.op.kind!=="probe"){
        simulate(d,args);
        d.last=args.request;
        return await save(ctx,s)?publicView(s):publicView(await current(ctx),"stale");
      }
      if(d.probes>=3) return publicView(s,"limit");
      if(args.fault!=="normal") return publicView(s,"denied");
      if(!ctx.agent || typeof ctx.agent.spawnTask!=="function") return publicView(s,"unavailable");
      const now=Date.now();
      const j:Job={request:args.request,ticket:crypto.randomUUID(),receipt:"",started:now,until:now+120000};
      Object.assign(d,{last:args.request,job:j,result:"waiting",probes:d.probes+1,
        proof:"",capability:"unknown",elapsed:0});
      if(!await save(ctx,s)) return publicView(await current(ctx),"stale");
      // Only validated UUIDs are interpolated. Never send an item, URL or user-authored text.
      const prompt=[
        "你只负责本私有测试空间的一次模拟往返。只调用本空间 labDevice 和 labFinish 各一次。",
        "禁止读取聊天、文件、记忆或设备列表，禁止外发、联网、调用真实设备和其他工具。不要启动新任务。",
        "若本回合已经显示的工具定义含设备调用能力，capability 填 visible，明确无则 absent，不确定填 unknown。不要主动探测。",
        "先以这两个字段调用 labDevice "+JSON.stringify({request:j.request,ticket:j.ticket}),
        "成功后使用相同两字段、返回的完整 receipt 以及 capability 调用 labFinish。失败就停止，不重试。不输出编号。"
      ].join("\n");
      let accepted=false;
      try {
        const res=await ctx.agent.spawnTask(prompt,{expectsAction:"labFinish"});
        accepted=res?.ok===true;
      } catch {
        // Transport failure is ambiguous. Keep the ticket until it expires.
        return publicView(await current(ctx));
      }
      const latest=await current(ctx);
      if(!accepted && latest.data.job?.ticket===j.ticket && latest.data.result==="waiting"){
        latest.data.job=null;
        latest.data.result="unavailable";
        await save(ctx,latest);
      }
      return publicView(await current(ctx));
    }
  }),
  labDevice:defineAction({
    description:"仅供隔离任务使用。生成一次性虚构回执。绝不访问实际设备。",
    request:ticket,response:z.object({ok:z.boolean(),receipt:z.string()}),
    async handler(ctx,a){
      const s=await current(ctx),d=s.data;
      const no={ok:false,receipt:""};
      if(!d.job || !matches(d,a) || d.job.receipt || d.result!=="waiting") return no;
      const receipt=crypto.randomUUID();
      d.job.receipt=receipt;
      d.result="issued";
      return await save(ctx,s)?{ok:true,receipt}:no;
    }
  }),
  labFinish:defineAction({
    description:"仅供本空间后台验证任务提交模拟回执及工具可见性。不可提交消息、设备名或任意文本。",
    request:finish,response:answer,
    async handler(ctx,a){
      const s=await current(ctx),d=s.data;
      if(!d.job || !matches(d,a) || d.result!=="issued" || a.receipt!==d.job.receipt) return {ok:false};
      d.elapsed=Math.max(0,Date.now()-d.job.started);
      d.proof=a.receipt.slice(-8);
      d.capability=a.capability;
      d.result="verified";
      d.job=null;
      return {ok:await save(ctx,s)};
    }
  }),
} satisfies ActionsModule;
