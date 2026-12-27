import { useEffect, useState, useRef } from "react";
import { createActionClient } from "@hatch/space-sdk/client";
import type { Actions } from "../../server/src/actions";
import "./lab.css";

const api=createActionClient<typeof Actions>();
type View=Awaited<ReturnType<typeof api.labView>>;
type Cmd=Parameters<typeof api.labRun>[0];
type Op=Cmd["op"];
const faults={normal:"正常",offline:"模拟离线",wrong:"错误回执",loss:"回执丢失",denied:"拒绝批准"};
const labels={done:"完成",ignored:"忽略",cancelled:"取消事项"};
const states={pending:"待查看",done:"已完成",ignored:"已忽略",cancelled:"已取消"};
const results={
  ready:"演示已就绪",synced:"已核对模拟设备",changed:"模拟事项已更新",
  offline:"模拟设备离线，保留上次快照",wrong:"回执不匹配，结果未确认",unknown:"回执丢失，结果未确认",
  denied:"未获批准",waiting:"等待 Muse 后台接单",issued:"模拟设备已签发回执，等待回写",
  verified:"任务回写已核对",unavailable:"当前空间未能启动任务",expired:"任务已过期，未自动重试",
  busy:"已有任务进行中",stale:"状态有变化，请重新核对",limit:"本测试空间的任务次数已用完"
};
const names={a1:"核对活动时间",b2:"整理小组材料",c3:"归还借阅的书"};
const tabs=["今天","近七天","连接与旁聊"];
const cap={visible:"自报可见",absent:"自报不可见",unknown:"未知"};
const clock=(ms:number)=>new Date(ms).toLocaleTimeString("zh-CN",{hour12:false});
export function App(){
  const [v,set]=useState<View|null>(null);
  const [tab,go]=useState(0);
  const [fault,choose]=useState<Cmd["fault"]>("normal");
  const [pending,ask]=useState<{op:Op;revision:number}|null>(null);
  const [busy,lock]=useState(false);
  const [error,fail]=useState(false);
  const gate=useRef(false);
  const seq=useRef(0);
  async function call(cmd?:Cmd){
    if(gate.current)return;
    gate.current=true;
    lock(true);
    const n=++seq.current;
    let timer:ReturnType<typeof setTimeout>|undefined;
    try{
      const reply=await Promise.race([cmd?api.labRun(cmd):api.labView({}),
        new Promise<never>((_,reject)=>{timer=setTimeout(()=>reject(Error("timeout")),18000);})]);
      if(n===seq.current){set(reply);fail(false);}
    }catch{fail(true);}
    finally{clearTimeout(timer);gate.current=false;lock(false);}
  }
  useEffect(()=>{void call();},[]);
  useEffect(()=>{
    if(!v?.deadline||error)return;
    const t=setInterval(()=>{if(!document.hidden)void call();},3000);
    return ()=>clearInterval(t);
  },[v?.deadline,error]);
  const blocked=busy||!!v?.deadline||error||!!pending;
  const uncertain=!!v&&["unknown","wrong","stale","offline"].includes(v.result);
  const action=(op:Op)=>{if(v&&!blocked)ask({op,revision:v.revision});};
  function run(op:Op,revision:number){
    ask(null);
    if(op.kind==="reset")choose("normal");
    if(typeof globalThis.crypto?.randomUUID!=="function"){fail(true);return;}
    void call({op,revision,request:crypto.randomUUID(),fault:op.kind==="reset"?"normal":fault});
  }
  const refs=(Object.keys(names) as Array<keyof typeof names>).slice(0,tab===0?2:3);
  const todo=refs.filter(r=>v?.snapshot[r]==="pending").length;
  const at=pending?.op;
  return <main className="rl">
    <header><div><small>RURI　/　SPACE LAB</small><h1>微信事项</h1></div><b>仅模拟</b></header>
    <nav>{tabs.map((t,i)=><button key={t} disabled={!!pending} aria-pressed={tab===i} onClick={()=>go(i)}>{t}</button>)}</nav>
    {error&&<section role="alert">连接中断，结果未确认。<button onClick={()=>call()} disabled={busy}>重新读取</button></section>}
    {!v&&!error&&<p>读取演示快照…</p>}
    {v&&<>
      <section className="lead">
        <div><small>{tab===2?"模拟链路":tabs[tab]+" · 待查看"}</small>
        <h2>{tab===2?(fault==="offline"?"离线":"演示中"):todo+" 项"}</h2></div>
        <button disabled={blocked} onClick={()=>run({kind:"refresh"},v.revision)}>核对快照</button>
      </section>
      <div role="status">{results[v.result]}<small>上次全量核对 {clock(v.synced)} · 虚构样本</small></div>
      {uncertain&&<p>先选正常，再核对快照。不会重发上次操作。</p>}
      {tab!==2?refs.map(r=><section key={r}>
        <div className="row"><strong>{names[r]}</strong><b>{states[v.snapshot[r]]}</b></div>
        <small>{r==="a1"?"今天 09:30":r==="b2"?"今天 14:00":"昨天 15:00"} · 模拟来源 {r.toUpperCase()}</small>
        {v.snapshot[r]==="pending"&&<div className="row buttons">{(Object.keys(labels) as Array<keyof typeof labels>).map(m=>
          <button key={m} disabled={blocked||uncertain} onClick={()=>action({kind:"mark",ref:r,mode:m})}>{labels[m]}</button>)}</div>}
      </section>):<>
        <section>{[["Alpha 模拟设备",fault==="offline"?"离线":"在线"],["待补查会话","1"],["回执不明批次","1"],["微信实收","未核实"],["旁聊评估","保持原聊 · 2 批"],["真实 Gadget","未连接"]].map(([a,b])=><div key={a} className="row line"><span>{a}</span><strong>{b}</strong></div>)}</section>
        <section><h3>后台往返验证</h3>
          <p>只交换随机编号。后台自报工具可见性，实际设备权限仍未验证。</p>
          {v.proof&&<div className="proof">最近回执 …{v.proof} · {(v.ageMs/1000).toFixed(1)} 秒 · {cap[v.capability]}</div>}
          <button className="primary" disabled={blocked||v.quota<1||fault!=="normal"||uncertain} onClick={()=>action({kind:"probe"})}>验证后台</button>
          <small>须选择正常模式 · 还可发起 {v.quota} 次</small>
        </section>
      </>}
      <footer><label>模拟条件 <select aria-label="模拟条件" value={fault} disabled={blocked} onChange={e=>choose(e.target.value as Cmd["fault"])}>
        {Object.entries(faults).map(([k,n])=><option key={k} value={k}>{n}</option>)}</select></label>
        <button disabled={blocked} onClick={()=>action({kind:"reset"})}>重置演示</button></footer>
      <small>隔离测试 · 无真实消息 · 不会操作微信</small>
    </>}
    {at&&pending&&<div className="shade"><section role="dialog" aria-modal="true" aria-label="确认操作">
      <h3>{at.kind==="mark"?labels[at.mode]+" · "+names[at.ref]:at.kind==="probe"?"发起一次 Muse 后台任务？":"恢复初始样本？"}</h3>
      <p>{at.kind==="probe"?"可能消耗一次任务额度。限时两分钟，不访问真实设备。":at.kind==="reset"?"清空模拟操作和回执，已用验证次数保留。":"只更改虚构样本。模拟条件为「"+faults[fault]+"」。"}</p>
      <div className="row"><button autoFocus onClick={()=>ask(null)}>返回</button>
      <button className="primary" onClick={()=>run(at,pending.revision)}>确认</button></div>
    </section></div>}
  </main>;
}
