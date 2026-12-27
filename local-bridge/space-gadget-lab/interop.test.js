// Test receiver against Python's actual V6 response in a network-blocked process.
import test from "node:test"
import assert from "node:assert/strict"
import { spawnSync } from "node:child_process"
import { fileURLToPath } from "node:url"
import { sha256, simulationReceiver } from "./host-check.js"

test("fresh V6 SDK fixture to JS digest, then replay rejection", async () => {
  const root = fileURLToPath(new URL(".", import.meta.url))
  const python = process.env.LAB_PY
  assert.ok(python, "Set LAB_PY to the isolated SDK interpreter")
  const code = [
    "import asyncio,json,sys",
    "sys.path.insert(0,sys.argv[1])",
    "import offline_test as t",
    "stats,wire,expected,grant=asyncio.run(t.Delivery().exercise('ok'))",
    "assert not t.attempts and stats['sends']==6 and stats['closed']",
    "p=wire[-1]['payload']",
    "print(json.dumps([grant,expected,p['receipt'],p['code']]))"
  ].join("\n")
  const child = spawnSync(python, ["-I", "-B", "-X", "utf8", "-c", code, root],
    { windowsHide: true, shell: false, timeout: 15000, encoding: "utf8", maxBuffer: 16384 })
  assert.equal(child.status, 0, "isolated SDK fixture failed")
  const [grant, expected, receipt, codeResult] = JSON.parse(child.stdout)
  const ticket = crypto.randomUUID()
  const finish = simulationReceiver({ start: 0, ticket, H: await sha256(grant), expected })
  const input = { ticket, receipt, code: codeResult }
  assert.equal(await finish(input, 1), "matched")
  assert.equal(await finish(input, 2), "expired_or_used")
})
