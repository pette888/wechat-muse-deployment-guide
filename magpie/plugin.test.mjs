import { expect, test } from "bun:test"
import { join } from "node:path"
import { readFileSync } from "node:fs"
import { summarize, handler, installer } from "./service.mjs"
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
  const key = (await page.text()).match(/name="muse-view" content="([^"]+)"/)[1]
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
