import { execFile } from "node:child_process"
import { existsSync, readFileSync } from "node:fs"
import { join, relative, sep } from "node:path"
import { homedir } from "node:os"
import { promisify } from "node:util"

const directory = import.meta.dir
const run = promisify(execFile)
const root = join(directory, "..")
const safeCount = n => Number.isSafeInteger(n) && n >= 0 ? n : null
const fresh = (stamp, seconds, now) => safeCount(stamp) !== null && stamp <= now && now - stamp < seconds

function reading(value) {
  if (!value || !safeCount(value.at)) return null
  return { at: value.at, ok: value.ok === true, partial: value.incomplete !== false,
    more: value.hasMore === true, pending: safeCount(value.pending) }
}

export function summarize(value, now = Math.floor(Date.now() / 1000)) {
  if (value?.state !== "ok") {
    return { state: ["absent", "unsupported"].includes(value?.state) ? value.state : "unavailable" }
  }
  const h = value.review ?? {}, care = value.care
  const pulse = fresh(h.time, 45, now)
  const tray = fresh(value.tray?.at, 30, now) && value.tray.live === true
  const privacy = pulse && h.magpie_online === true
  const online = pulse && tray && privacy && h.running === true && h.route_unavailable === false
    && ["alpha", "muse", "scheduled_ready", "analysis_only", "immediate"].every(k => h[k] === true)
  const report = {
    state: value.paused ? "paused" : !pulse ? "stale" : online ? "online" : "check",
    at: safeCount(h.time), tray, alpha: pulse && h.alpha === true, muse: pulse && h.muse === true,
    privacy,
    alerts: reading(value.alerts), daily: reading(value.daily),
    waiting: safeCount(h.waiting), retry: safeCount(h.privacy_retry), gaps: safeCount(h.gaps),
    uncertain: safeCount(h.send_unknown), wake: safeCount(h.wake_pending), processed: safeCount(h.privacy_processed),
    errors: safeCount(h.privacy_errors), incomplete: h.incomplete !== false
  }
  if (care) {
    report.care = { at: safeCount(care.at), manual: care.manual === true, active: care.enabled === true && fresh(care.at, 660, now),
      error: care.error === true, answered: safeCount(care.answered), received: safeCount(care.received),
      uncertain: safeCount(care.uncertain) }
    for (const k of ["reported", "existing", "internal", "pending", "unknown"]) {
      report.care[k] = safeCount(care.counts?.[k])
    }
  }
  return report
}

export async function readStatus() {
  if (process.platform !== "win32") return { state: "unsupported" }
  const shell = join(process.env.SystemRoot || "C:\\Windows", "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
  try {
    // Only a fixed, packaged reader is run. No shell, path or flags come from HTTP.
    const { stdout } = await run(shell, ["-NoLogo", "-NoProfile", "-NonInteractive", "-File", join(directory, "status.ps1")],
      { timeout: 12000, windowsHide: true, maxBuffer: 16384, encoding: "utf8" })
    return summarize(JSON.parse(stdout))
  } catch {
    return { state: "unavailable" }
  }
}

// Never put an absolute path, Windows profile name or a caller-supplied path in a command.
export function installer(path, home) {
  const sub = relative(home, path).split(sep).join("/")
  if (!/^\.config\/magpie\/plugins\/node_modules\/(?:@[a-z0-9_-]+\/)?[a-z0-9_.-]+$/i.test(sub)
      || sub.split("/").includes("..")) return ".\\install.ps1"
  return "(Join-Path $HOME '" + sub + "/install.ps1')"
}

export function handler(port, probe = readStatus) {
  const origin = "http://127.0.0.1:" + port
  const token = crypto.randomUUID()
  const template = readFileSync(join(directory, "index.html"), "utf8")
  const assets = new Map([["/ui.css", "ui.css"], ["/ui.js", "ui.js"], ["/icon.svg", "boot/icon.svg"]])
  const kit = ["install.ps1", "deploy.py", "scripts/windows_setup.py", "local-bridge/v14_magpie.py",
    "local-bridge/ruri-link/inbox.py", "templates/muse-daily.txt"].every(name => existsSync(join(root, name)))
  let inFlight, last = 0, cached
  async function status() {
    if (cached && Date.now() - last < 5000) return cached
    inFlight ??= probe().then(result => {
      cached = { ...result, kit, installer: installer(root, homedir()) }
      last = Date.now()
      return cached
    }).finally(() => { inFlight = undefined })
    return inFlight
  }
  return async req => {
    const url = new URL(req.url), source = req.headers.get("origin")
    if (url.origin !== origin || req.headers.get("host") !== url.host || source && source !== "null" && source !== origin)
      return new Response(null, { status: 403 })
    const headers = new Headers({
      "cache-control": "no-store", "x-content-type-options": "nosniff", "referrer-policy": "no-referrer",
      "content-security-policy": "default-src 'none'; script-src 'self'; img-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self' wails: http://wails.localhost https://wails.localhost http://localhost:* http://127.0.0.1:*"
    })
    // A sandboxed page needs CORS for its POST only. It must never fetch the HTML token cross-origin.
    if (source === "null" && url.pathname === "/status") {
      headers.set("access-control-allow-origin", "null")
      headers.set("access-control-allow-headers", "x-muse-view")
      headers.set("access-control-allow-methods", "POST, OPTIONS")
    }
    if (req.method === "GET" && url.pathname === "/") {
      headers.set("content-type", "text/html; charset=utf-8")
      return new Response(template.replace("VIEW_TOKEN", token), { headers })
    }
    if (req.method === "GET" && assets.has(url.pathname)) {
      return new Response(Bun.file(join(directory, assets.get(url.pathname))), { headers })
    }
    if (url.pathname === "/status") {
      if (req.method === "OPTIONS") return new Response(null, { status: 204, headers })
      if (req.method !== "POST" || req.headers.get("x-muse-view") !== token)
        return new Response(null, { status: 403, headers })
      try { return Response.json(await status(), { headers }) }
      catch { return Response.json({ state: "unavailable" }, { status: 503, headers }) }
    }
    return new Response(null, { status: 404, headers })
  }
}

export async function start(port) {
  const fetch = handler(port)
  const deadline = Date.now() + 5000
  for (;;) {
    try {
      return Bun.serve({ hostname: "127.0.0.1", port, fetch, development: false, maxRequestBodySize: 512 })
    } catch (error) {
      if (error.code !== "EADDRINUSE" || Date.now() >= deadline) throw error
      await Bun.sleep(250)
    }
  }
}
