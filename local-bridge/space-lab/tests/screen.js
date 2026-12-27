const {chromium}=require('playwright-core');
const {host,root}=require('./harness');
const assert=require('node:assert/strict');
const esbuild=require('esbuild');
const path=require('node:path');
async function main(){
  const build=await esbuild.build({write:false,bundle:true,jsx:'automatic',platform:'browser',
    define:{'process.env.NODE_ENV':'"production"'},minify:true,absWorkingDir:root,outfile:'lab.js',
    stdin:{contents:'import{createRoot}from"react-dom/client";import{App}from"./client/src/App";createRoot(document.getElementById("app")).render(<App/>);',loader:'tsx',resolveDir:root},
    plugins:[{name:'offline',setup(b){
      b.onResolve({filter:/^@hatch\/space-sdk\/client$/},()=>({path:'fake',namespace:'fake'}));
      b.onLoad({filter:/.*/,namespace:'fake'},()=>({contents:
        'export const createActionClient=()=>({labView:a=>window.action("labView",a), labRun:a=>window.action("labRun",a)})'}));
    }}]});
  const body=ext=>build.outputFiles.find(f=>f.path.endsWith(ext)).text;
  const html='<!doctype html><html lang="zh"><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>body{margin:0}'+body('.css')+'</style><div id="app"></div><script>'+body('.js')+'</script></html>';
  const browser=await chromium.launch({channel:'chrome',headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run','--disable-component-update','--host-resolver-rules=MAP * ~NOTFOUND']});
  try{
    for(const [width,height] of [[320,700],[390,844],[1366,900]]){
      const h=host(), errors=[],traffic=[];
      const ctx=await browser.newContext({viewport:{width,height},offline:true,serviceWorkers:'block'});
      await ctx.route('**/*',r=>{traffic.push(r.request().url());return r.abort();});
      await ctx.exposeFunction('action',async(name,args)=>{
        if(!['labView','labRun'].includes(name))throw Error('denied');
        const r=await h.call(name,args);
        if(name==='labRun'&&r.result==='waiting')await h.complete();
        return r;
      });
      const page=await ctx.newPage();
      page.setDefaultTimeout(4500);
      page.on('pageerror',e=>errors.push(e.message));
      await page.evaluate(()=>{if(!crypto.randomUUID)crypto.randomUUID=()=>{
        const bytes=crypto.getRandomValues(new Uint8Array(16));bytes[6]=(bytes[6]&15)|64;bytes[8]=(bytes[8]&63)|128;
        return Array.from(bytes,(n,i)=>[4,6,8,10].includes(i)?'-'+n.toString(16).padStart(2,'0'):n.toString(16).padStart(2,'0')).join('');
      };});
      await page.setContent(html);
      const click=n=>page.getByRole('button',{name:n,exact:true}).first().click();
      const seen=s=>page.getByText(s,{exact:false}).first().waitFor();
      const fits=async()=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await seen('2 项');await fits();
      await click('完成');await click('返回');await seen('2 项');
      await click('完成');await click('确认');await seen('已完成');
      await click('近七天');await seen('归还借阅');await fits();
      await page.getByRole('combobox').selectOption('loss');
      await click('取消事项');await click('确认');await seen('结果未确认');
      await page.getByRole('combobox').selectOption('normal');await click('核对快照');await seen('已取消');
      await page.getByRole('combobox').selectOption('offline');
      await click('核对快照');await seen('模拟设备离线');await fits();
      await page.getByRole('combobox').selectOption('wrong');
      await click('核对快照');await seen('回执不匹配');
      await page.getByRole('combobox').selectOption('normal');await click('核对快照');await seen('已核对模拟设备');
      if(process.env.LAB_SHOTS)await page.screenshot({path:path.join(process.env.LAB_SHOTS,'items-'+width+'.png'),fullPage:true});
      await click('连接与旁聊');await fits();
      await click('验证后台');await click('确认');await seen('任务回写已核对');await fits();
      assert.equal(h.tasks.length,1);
      if(process.env.LAB_SHOTS)await page.screenshot({path:path.join(process.env.LAB_SHOTS,'check-'+width+'.png'),fullPage:true});
      await click('重置演示');await click('确认');await seen('还可发起 2 次');
      await click('今天');await seen('2 项');
      assert.deepEqual(errors,[]);assert.deepEqual(traffic,[]);
      console.log('PASS',width,'requests',traffic.length);
      await ctx.close();h.close();
    }
  }finally{await browser.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
