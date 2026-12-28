const retry = document.querySelector("button")
async function openBridge() {
  retry.hidden = true
  try {
    const host = window.magpie
    const theme = await host?.ready
    const settings = await host?.options?.get()
    const port = Number(settings?.port ?? 43877)
    if (!Number.isInteger(port) || port < 1024 || port > 65535) throw Error()
    if (!host?.service && !/^(?:localhost|[\w.-]+\.localhost|127\.0\.0\.1|\[::1\])$/.test(location.hostname)) throw Error()
    const target = new URL(host?.service || "http://127.0.0.1:" + port + "/", location.href)
    if (!["http:", "https:"].includes(target.protocol)) throw Error()
    if (!target.pathname.endsWith("/")) target.pathname += "/"
    if (theme) target.searchParams.set("theme", theme.dark ? "dark" : "light")
    location.replace(target.href)
  } catch {
    document.querySelector("#state").textContent = "请核对喜鹊插件的本机端口和服务代理。"
    retry.hidden = false
  }
}
retry.onclick = openBridge
openBridge()
