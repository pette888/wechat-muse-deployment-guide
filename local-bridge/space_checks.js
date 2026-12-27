// Headless contract tests for the bundled demo. No web, account or device APIs.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(__dirname+"/Muse-Space.html","utf8");
class N{
  constructor(){this.children=[];this.dataset={};this.textContent=""}
  setAttribute(k,v){this[k]=v}
  append(n){this.children.push(n)}
  replaceChildren(){this.children=[]}
  get content(){return this.textContent+this.children.map(x=>x.content).join("")}
}
const nodes={},buttons=["today","week","status"].map(view=>Object.assign(new N(),{dataset:{view}}));
const document={getElementById:id=>nodes[id]??=new N(),querySelectorAll:()=>buttons,createElement:()=>new N()};
const code=html.split("<script>")[1].split("</script>")[0];
assert.doesNotMatch(code,/fetch\(|XMLHttpRequest|innerHTML|localStorage|WebSocket|eval\(/);
const checks=`
(async()=>{
 await refresh("today");assert.match($("view").content,/组会/);
 await refresh("week");assert.equal(lastData.items.length,4);
 await refresh("status");assert.match($("view").content,/尚未核实/);
 await refresh("today");const current=rows[0];
 await mark(current,"done");assert.equal(current.state,"done");
 $("reset").onclick();await refresh("today");assert.equal(rows[0].state,"pending");
 const original=callTool;
 callTool=async()=>{throw Error()};
 await mark(rows[0],"done");assert.equal(rows[0].state,"pending");assert.match($("note").textContent,/未确认/);
 await refresh("today");assert.match($("note").textContent,/暂不可用/);
 callTool=async()=>({ref:"wrong",state:"done"});
 await mark(rows[0],"done");assert.equal(rows[0].state,"pending");
 callTool=original;await refresh("today");
})()`;
vm.runInNewContext(code+checks,{assert,document,confirm:()=>true}).then(()=>console.log("SPACE_DEMO_PASS")).catch(e=>{console.error(e);process.exitCode=1});
