import { start } from "./magpie/service.mjs"

// Magpie invokes every exported function. Keep one service per plugin host.
let running
export default async function WechatMuse(_input, options = {}) {
  const port = Number(options?.port ?? 43877)
  if (!Number.isInteger(port) || port < 1024 || port > 65535) throw Error("Invalid Muse Bridge port")
  running ??= start(port)
  try { await running } catch (error) { running = undefined; throw error }
  return {}
}
