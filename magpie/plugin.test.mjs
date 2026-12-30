import { expect, test } from "bun:test"
import { join } from "node:path"
import { readFileSync } from "node:fs"
import { runInNewContext } from "node:vm"
import { summarize, handler, installer, hasKit } from "./service.mjs"
import WechatMuse from "../index.mjs"

const t = 1000000
function snapshot() {
  return {
    state: "ok", tray: { live: true, at: t },
    review: { time: t, alpha: true, muse: true, scheduled_ready: true, analysis_only: true,
      immediate: true, running: true, magpie_online: true, route_unavailable: false,
      waiting: 0, privacy_retry: 0, gaps: 0, send_unknown: 0, wake_pending: 0, incomplete: false },
    daily: { at: t - 1, ok: true, incomplete: false, hasMore: true, pending: 3 },
    care: { enabled: true, at: t, answered: 1, received: 2, counts: { pending: 1, existing: 0 } }
  }
}

test("Magpie, daily pagination and technical receipts are distinct", () => {
  const s = summarize(snapshot(), t)
  expect(s).toMatchObject({ state:"online",  privacy:true, retry:0, waiting:0, wake:0,
    processed:null, daily:{ more:true, pending:3 }, care:{active:true, existing:0, reported:null} })
})
test("a disconnected Magpie does not silently switch to local models", () => {
  const h = snapshot()
  Object.assign(h.review, { magpie_online:false, npu_online:true, guard_online:true })
  expect(summarize(h,t)).toMatchObject({state:"check",privacy:false})
  delete h.review.magpie_online
  expect(summarize(h,t)).toMatchObject({state:"check",privacy:false})
  delete h.review.guard_online
  expect(summarize(h,t).state).toBe("check")
})
test("old, future and paused readings never appear online", () => {
  const h = snapshot()
  expect(summarize(h, t+30).state).toBe("check")
  expect(summarize(h, t+45).state).toBe("stale")
  expect(summarize(h, t-1).state).toBe("stale")
  expect(summarize(h, t+660).care.active).toBe(false)
  expect(summarize({...h,paused:true}, t).state).toBe("paused")
  for (const k of ["muse","alpha","immediate","scheduled_ready","analysis_only","running","route_unavailable"]) {
    const item = snapshot()
    delete item.review[k]
    expect(summarize(item,t).state).toBe("check")
  }
})
test("only status labels and numeric counters cross the process boundary", () => {
  const h = snapshot()
  Object.assign(h.review, {account:"PRIVATE",secret:"PRIVATE",waiting:-1,privacy_retry:"PRIVATE"})
  h.care.counts.existing = "PRIVATE"
  h.daily.content = "PRIVATE"
  expect(JSON.stringify(summarize(h,t))).not.toContain("PRIVATE")
  expect(summarize(h,t)).toMatchObject({waiting:null,retry:null,care:{existing:null}})
  for (const state of ["absent","unsupported"]) expect(summarize({state,secret:1})).toEqual({state})
  for (const x of [null,{}, {state:"PRIVATE"}]) expect(summarize(x)).toEqual({state:"unavailable"})
})
function panel() {
  const html = readFileSync(join(import.meta.dir,"index.html"),"utf8")
  const nodes = Object.fromEntries([...html.matchAll(/ id="([^"]+)"/g)].map(([,id]) => [id, {}]))
  nodes.refresh.disabled = true
  const ctx = { document:{documentElement:{dataset:{}},getElementById:id=>nodes[id],querySelectorAll:()=>[]},
    parent:null, window:null, URLSearchParams, location:{search:"?theme=light"}, setInterval() {} }
  runInNewContext(readFileSync(join(import.meta.dir,"ui.js"),"utf8"), ctx)
  return {nodes, render:ctx.render}
}
test("continued rounds, closed internal threads and delivery uncertainty stay separate", () => {
  const h=snapshot()
  Object.assign(h.care,{lastSubscription:t-20, uncertain:1, history:"PRIVATE", audit:{question:"PRIVATE"}})
  Object.assign(h.care.counts,{continued:3,internal:2,reported:1,unknown:0})
  const s=summarize(h,t)
  expect(s.care).toMatchObject({continued:3,internal:2,uncertain:1,lastSubscription:t-20})
  expect(JSON.stringify(s)).not.toContain("PRIVATE")
  const {nodes,render}=panel()
  render(s)
  expect(nodes.continued.textContent).toBe(3)
  expect(nodes.internal.textContent).toBe("2 / 1")
  expect(nodes.care.textContent).toContain("上次订阅")
  h.care.lastSubscription=t+1
  h.care.counts.continued=-1
  render(summarize(h,t))
  expect(nodes.care.textContent).not.toContain("上次订阅")
  expect(nodes.continued.textContent).toBe("—")
  h.care.manual=true
  h.care.error=true
  render(summarize(h,t))
  expect(nodes.care.textContent).toContain("检查失败")
})
test("an intentional group wait never masks errors or implies a failed handoff", () => {
  const h=snapshot()
  const {nodes,render}=panel()
  Object.assign(h.review,{waiting:4,grouping:true})
  const msg=() => { render(summarize(h,t)); return nodes.hint.textContent }
  expect(msg()).toContain("合并")
  expect(nodes.waiting.textContent).toBe(4)
  expect(nodes.light.className).toContain("good")
  h.review.privacy_retry=1
  expect(msg()).not.toContain("合并")
  h.review.privacy_retry=0
  h.review.incomplete=true
  expect(msg()).toContain("合并")
  expect(nodes.processed.textContent).toContain("历史消息覆盖不完整")
  h.review.waiting=0
  expect(msg()).not.toContain("合并")
  Object.assign(h.review,{waiting:2,grouping:"true"})
  expect(msg()).not.toContain("合并")
  h.review.grouping=true
  h.review.muse=false
  expect(msg()).toContain("Muse")
  expect(summarize(h,t+45).grouping).toBe(false)
})
test("the panel explains hidden checks and separates history from pending work", () => {
  const {nodes, render} = panel()
  for (const [key, cause] of [["route_unavailable","投递线路"],["immediate","即时提醒"],
    ["scheduled_ready","定时读取"],["running","审阅服务"],["analysis_only","分析授权"]]) {
    const h = snapshot()
    h.review[key] = !h.review[key]
    render(summarize(h,t))
    expect(nodes.hint.textContent).toContain(cause)
  }
  const h = snapshot()
  h.review.incomplete = true
  render(summarize(h,t))
  expect(nodes.privacy.textContent).toBe("最近调用成功")
  expect(nodes.hint.textContent).toContain("历史消息覆盖不完整，当前没有待处理")
  expect(nodes.processed.textContent).not.toContain("历史消息覆盖不完整")
  h.review.waiting = 1
  render(summarize(h,t))
  expect(nodes.hint.textContent).toContain("有待处理")
  expect(nodes.processed.textContent).toContain("历史消息覆盖不完整")
  delete h.review.waiting
  render(summarize(h,t))
  expect(nodes.hint.textContent).toContain("尚未核实")
})
test("deployment needs the installer modules, Windows app and both task templates", () => {
  const files = new Set()
  const file = {isFile:()=>true,size:1}
  expect(hasKit(path => { files.add(path); return file })).toBe(true)
  const app = readFileSync(join(import.meta.dir,"../scripts/windows_setup.py"),"utf8")
    .match(/APP_FILES = """([^"]+)"""/)[1].trim().split(/\s+/)
  for (const name of app) expect(files.has(join(import.meta.dir,"../local-bridge",name))).toBe(true)
  for (const name of ["deploy_windows.py","remote_loader.py","reply_recovery.py","muse-alerts.txt","muse-daily.txt","paired.py","channel.py","room_binding.py","inbox.py"]) {
    expect(hasKit(path => path.endsWith(name) ? {...file,size:0} : file)).toBe(false)
  }
  expect(hasKit(() => { throw Error("unreadable") })).toBe(false)
  expect(hasKit(() => ({isFile:()=>false,size:1}))).toBe(false)
})
test("an unverified kit cannot leave an old install command available", () => {
  const {nodes, render} = panel()
  const ready = {state:"absent", kit:true, installer:".\\install.ps1"}
  for (const state of [{...ready,kit:false}, {...ready,state:"unavailable"}, {state:"expired"}, {state:"absent"}]) {
    render(ready)
    expect(nodes.commands.disabled).toBe(false)
    expect(nodes.install.textContent).toContain("--apply --interactive")
    render(state)
    expect(nodes.commands).toMatchObject({disabled:true,hidden:true})
    expect(nodes.install.textContent + nodes.inspect.textContent).toBe("")
  }
})
test("installation has a single privacy path", () => {
  const page = readFileSync(join(import.meta.dir,"index.html"),"utf8")
  const ui = readFileSync(join(import.meta.dir,"ui.js"),"utf8")
  expect(page).toContain("喜鹊脱敏")
  expect(page + ui).not.toMatch(/name="mode"|--magpie|--messaging-only|NPU|双模型/i)
  expect(ui).toContain('launcher + " --json"')
})
test("commands reveal neither home directories nor arbitrary plugin paths", () => {
  const home = join(import.meta.dir,"test-user")
  const dir = join(home,".config/magpie/plugins/node_modules")
  expect(installer(join(dir,"@demo/muse"),home)).toBe("(Join-Path $HOME '.config/magpie/plugins/node_modules/@demo/muse/install.ps1')")
  for (const path of [home,join(dir,"bad'input"),join(dir,"..","muse"),join(dir,"abc/xyz/other")]) {
    expect(installer(path,home)).toBe(".\\install.ps1")
  }
})
test("the bundled page and service port agree with the manifest", () => {
  const manifest = JSON.parse(readFileSync(join(import.meta.dir,"../package.json")))
  const { page, options } = manifest.magpie
  expect(page.service.port).toBe(options[page.service.option])
  for (const file of [manifest.main, page.icon, page.file]) expect(readFileSync(join(import.meta.dir,"..",file)).length).toBeGreaterThan(0)
  const boot = readFileSync(join(import.meta.dir,"..",page.file),"utf8")
  expect(boot).toMatch(/src="_magpie\/bridge.js"[\s\S]+src="boot.js"/)
  expect(readFileSync(join(import.meta.dir,"boot/boot.js"),"utf8")).toContain(String(page.service.port))
})
test("discovery metadata matches the sidebar and stays within the catalog limits", () => {
  const manifest = JSON.parse(readFileSync(join(import.meta.dir,"../package.json")))
  const {name, summary, icon, page} = manifest.magpie
  expect(name).toBe(page.titles.zh)
  expect(Buffer.byteLength(name)).toBeLessThanOrEqual(80)
  expect(manifest.keywords).toContain("magpie-plugin")
  for (const lang of ["zh","zh-TW","en"]) {
    expect(summary[lang].trim().length).toBeGreaterThan(0)
    expect(Buffer.byteLength(summary[lang])).toBeLessThanOrEqual(300)
  }
  const repo = manifest.repository.url.replace("git+https://github.com/","").replace(/\.git$/,"")
  expect(icon).toBe("https://raw.githubusercontent.com/" + repo + "/main/" + page.icon)
  expect(manifest.bugs.url).toBe("https://github.com/" + repo + "/issues")
})
test("entry refuses ports outside the user range", async () => {
  for (const port of [0,80,1000.1,65536,"invalid"]) await expect(WechatMuse(null,{port})).rejects.toThrow()
})
test("sandbox uses a token and only the status route permits its null origin", async () => {
  let calls = 0
  const route = handler(43877, async () => { calls++; return {state:"absent"} })
  const origin = "http://127.0.0.1:43877"
  const req = (path,method="GET",headers={}) => route(new Request(origin+path, {method,headers:{host:"127.0.0.1:43877",...headers}}))
  const page = await req("/","GET",{origin:"null"})
  expect(page.headers.has("access-control-allow-origin")).toBe(false)
  expect(page.headers.get("content-security-policy")).toContain("default-src 'none'")
  const html = await page.text()
  const {version} = JSON.parse(readFileSync(join(import.meta.dir,"../package.json"),"utf8"))
  expect(html).toContain("本机只读 · v" + version)
  expect(html).toContain('id="commands" aria-label="部署命令" disabled hidden')
  const key = html.match(/name="muse-view" content="([^"]+)"/)[1]
  expect(key).not.toBe("VIEW_TOKEN")
  const headers = {origin:"null","x-muse-view":key}
  expect((await req("/status","OPTIONS",headers)).status).toBe(204)
  for (const [method,extra] of [["GET",headers],["POST",{}],["POST",{...headers,host:"bad.invalid"}],
    ["POST",{...headers,origin:"https://bad.invalid"}],["POST",{...headers,"x-muse-view":"wrong"}]]) {
    expect((await req("/status",method,extra)).status).toBe(403)
  }
  for (const path of ["/status.ps1","/boot/../service.mjs","/install.ps1","/login","/%2e%2e/package.json"]) {
    expect((await req(path)).status).toBe(404)
  }
  expect(calls).toBe(0)
  const result = await req("/status","POST",headers)
  expect(result.headers.get("access-control-allow-origin")).toBe("null")
  expect(await result.json()).toMatchObject({state:"absent",kit:true})
  expect(calls).toBe(1)
})
test("live loopback requests share one read and never expose errors", async () => {
  let serve, calls = 0
  const server = Bun.serve({port:0,hostname:"127.0.0.1",fetch:r=>serve(r)})
  const url = "http://127.0.0.1:"+server.port
  const post = async () => {
    const key = (await (await fetch(url+"/")).text()).match(/name="muse-view" content="([^"]+)"/)[1]
    return fetch(url+"/status",{method:"POST",headers:{"x-muse-view":key}})
  }
  try {
    serve = handler(server.port, async () => { calls++; await Bun.sleep(20); return {state:"paused"} })
    for (const [path,type] of [["/","text/html"],["/ui.js","javascript"],["/ui.css","text/css"],["/icon.svg","image/svg+xml"]]) {
      const res = await fetch(url+path)
      expect(res.status).toBe(200)
      expect(res.headers.get("content-type")).toContain(type)
      expect((await res.text()).length).toBeGreaterThan(0)
    }
    const replies = await Promise.all([post(),post(),post()])
    replies.push(await post())
    for (const r of replies) expect(await r.json()).toMatchObject({state:"paused",kit:true})
    expect(calls).toBe(1)
    serve = handler(server.port, async () => { throw Error("PRIVATE") })
    expect(await (await post()).json()).toEqual({state:"unavailable"})
  } finally { server.stop(true) }
})
