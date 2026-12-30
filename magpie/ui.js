const el = id => document.getElementById(id)
const put = (id, value) => { el(id).textContent = value ?? "—" }
const count = n => Number.isSafeInteger(n) && n >= 0 ? n : "—"
const when = n => n ? new Date(n * 1000).toLocaleString("zh-CN",
  {month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hour12:false}) : "暂无记录"
const theme = new URLSearchParams(location.search).get("theme")
document.documentElement.dataset.theme = theme || (matchMedia("(prefers-color-scheme:dark)").matches ? "dark" : "light")

function show(panel) {
  for (const button of document.querySelectorAll("[data-panel]")) {
    const active = button.dataset.panel === panel
    button.setAttribute("aria-pressed", String(active))
    el(button.dataset.panel).hidden = !active
  }
}
for (const b of document.querySelectorAll("[data-panel]")) b.onclick = () => show(b.dataset.panel)
el("start").onclick = () => show("setup")

function commands({kit, installer: launcher, state}) {
  const ready = kit === true && !!launcher && ["absent","online","check","paused","stale"].includes(state)
  el("commands").hidden = el("commands").disabled = !ready
  if (!ready) {
    put("bundle", kit === false ? "部署文件缺失或无法读取，请重新获取完整包。" :
      state === "unsupported" ? "请在 Windows 电脑上打开安装工具。" : "暂时无法核实安装条件，请刷新或重新打开插件。")
    for (const id of ["inspect","install","where","feedback"]) put(id, "")
    return
  }
  put("bundle", "已找到部署所需文件。请先检查已有服务。")
  put("where", launcher.startsWith(".") ? "在完整插件目录或解压后的仓库根目录打开 PowerShell，运行下方命令。" :
    "在本机 PowerShell 中运行。命令使用已安装插件里的工具。")
  put("inspect", "& " + launcher + " --json")
  put("install", "& " + launcher + " --apply --interactive")
}

function requestWindow(method, params) {
  return new Promise((resolve, reject) => {
    const id = Math.random().toString(36).slice(2)
    function done(ok) {
      clearTimeout(timer)
      window.removeEventListener("message", receive)
      if (ok) resolve()
      else reject(Error("window"))
    }
    function receive(e) {
      if (e.source === parent && e.data?.magpie === 1 && e.data.id === id) done(!e.data.error)
    }
    const timer = setTimeout(() => done(false), 2500)
    window.addEventListener("message", receive)
    parent.postMessage({magpie:1, id, method, params}, "*")
  })
}
for (const btn of document.querySelectorAll("[data-copy]")) btn.onclick = async () => {
  const code = el(btn.dataset.copy)
  try {
    if (parent !== window) await requestWindow("text.copy", {text:code.textContent})
    else await navigator.clipboard.writeText(code.textContent)
    put("feedback", "已复制。请在本机核对命令后运行。")
  } catch {
    const range = document.createRange()
    range.selectNodeContents(code)
    getSelection().removeAllRanges()
    getSelection().addRange(range)
    put("feedback", "已选中命令，请按 Ctrl+C 复制。")
  }
}
if (parent !== window) document.querySelector("a").onclick = e => {
  e.preventDefault()
  const url = e.currentTarget.href
  requestWindow("url.open", {url}).catch(() => put("feedback", url))
}

const messages = {
  online:["本机审阅在线","微信消息流和 Muse 审阅已连接，最近一次喜鹊脱敏调用成功。"],
  check:["审阅配置待核对","请核对本机审阅服务和原有授权。"],
  stale:["审阅状态已过期","以下是上次记录的计数。请核对原服务是否运行。"],
  paused:["微信桥已暂停","插件保留了原有暂停设置。"],
  absent:["未检测到本机审阅服务","首次使用可查看随包安装工具。只使用 Linux 收发桥时，这里没有审阅数据。"],
  unsupported:["当前设备没有 Windows 审阅状态","完整状态页需要在运行微信桥的 Windows 电脑上打开。"],
  unavailable:["暂时无法读取状态","请核对本机账户和插件服务。已有绑定和任务保持原样。"],
  expired:["插件服务已重启","请重新打开侧栏中的 Muse 微信桥。"]
}
const checks = {
  tray:"托盘状态未更新或未就绪，请检查微信桥托盘程序。",
  alpha:"微信消息流未就绪，请检查 Alpha 的连接和主动推送。",
  privacy:"未确认最近一次脱敏调用成功，请核对喜鹊网关和专用线路。",
  muse:"Muse 审阅未连接，请核对分析设备和旁聊连接。",
  running:"审阅服务还未就绪，请检查本机服务状态后刷新。",
  analysis_only:"未确认审阅范围，请核对本机分析授权。",
  scheduled_ready:"定时读取接口未就绪，请检查本机补查和日报读取服务。",
  route:"提醒投递线路未就绪，请核对原有收件旁聊绑定。",
  immediate:"即时提醒未就绪，请核对本人微信的收件目标。"
}
function recent(id, r) {
  const result = !r ? "暂无记录" : !r.ok ? "失败" : r.partial ? "不完整" : r.more ? "有后续页" : r.pending ? "有待处理" : "正常"
  put(id, r ? when(r.at) + " · " + result : result)
  el(id).className = !r ? "" : !r.ok || r.partial ? "warn" : ""
}
function render(s) {
  const details = ["online","check","stale","paused"].includes(s.state)
  const [title, hint] = messages[s.state] || messages.unavailable
  const counters = [s.waiting, s.retry, s.gaps, s.uncertain, s.wake]
  const historyOnly = s.state === "online" && s.incomplete && counters.every(n => n === 0)
  const grouping = s.grouping && counters.slice(1).every(n => n === 0)
  const warning = !grouping && counters.some(n => n > 0) ? "有待处理或待核实的消息，请查看下方计数。" :
    counters.some(n => n == null) || s.incomplete == null ? "部分计数或历史覆盖情况尚未核实。" :
    historyOnly ? "历史消息覆盖不完整，当前没有待处理的消息。" : ""
  put("title", title)
  const batching = "正在合并群消息。安静 1 分钟、累计 3 分钟或批次已满时提交，私聊和点名优先。"
  put("hint", s.state === "check" ? checks[s.issue] || hint : grouping ? batching : (s.state === "online" && warning) || hint)
  put("stamp", details ? "状态更新 " + when(s.at) : "本机状态")
  el("light").className = "lamp " + (s.state === "online" && !warning ? "good" : "warn")
  el("details").hidden = !details
  el("stages").hidden = !details || ["paused", "stale"].includes(s.state)
  el("start").hidden = details
  commands(s)
  if (!details) return
  for (const [id, ok] of [["alpha", s.alpha && s.tray], ["privacy", s.privacy], ["muse", s.muse]]) {
    put(id, !ok ? "待核对" : id === "privacy" ? "最近调用成功" : "已连接")
    el(id).className = ok ? "good" : "warn"
  }
  for (const id of ["waiting","retry","gaps","uncertain"]) {
    put(id, count(s[id]))
    el(id).className = s[id] > 0 && id !== "waiting" ? "warn" : ""
  }
  put("processed", "本次启动后已处理 " + count(s.processed) + " 条，处理错误 " + count(s.errors) + " 次。审阅交接未决 " + count(s.wake) + " 条。" +
      (s.incomplete && !historyOnly ? "历史消息覆盖不完整。" : ""))
  recent("alerts", s.alerts)
  recent("daily", s.daily)
  const c = s.care
  el("receipts").hidden = !c || !c.at
  put("care", !c ? "尚无独立技术旁聊记录。原有消息审阅不受影响。" :
    (c.error ? "检查失败" : c.manual || c.active ? "最近检查" : "未确认运行") + " · " + when(c.at) +
    (c.lastSubscription ? "。上次订阅 " + when(c.lastSubscription) : ""))
  if (c) {
    put("answers", count(c.answered) + " / " + count(c.received))
    put("continued", count(c.continued))
    put("internal", count(c.internal) + " / " + count(c.uncertain))
    put("returned", count(c.reported) + " / " + count(c.existing))
    put("pending", count(c.pending) + " / " + count(c.unknown))
  }
}
async function refresh() {
  if (el("refresh").disabled) return
  el("refresh").disabled = true
  try {
    const reply = await fetch("./status", {method:"POST", credentials:"omit",
      headers:{"X-Muse-View":document.querySelector('meta[name="muse-view"]').content},
      signal:AbortSignal.timeout(16000)})
    if (!reply.ok) return render({state:reply.status === 403 ? "expired" : "unavailable"})
    render(await reply.json())
  } catch { render({state:"unavailable"}) }
  finally { el("refresh").disabled = false }
}
el("refresh").onclick = refresh
refresh()
setInterval(() => { if (!document.hidden && !el("overview").hidden) refresh() }, 30000)
