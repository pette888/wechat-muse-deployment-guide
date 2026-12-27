import test from "node:test"
import assert from "node:assert/strict"
import { hostCheck, ownerScope, sha256, simulationReceiver } from "./host-check.js"

const slug = "fixture-only"
const viewer = { source: "local", authenticated: true, isOwner: true, spaceSlug: slug,
  userId: "fixture", ownerUserId: "fixture" }
const handle = { ok: true, taskId: "offline-task", agentId: "offline-agent", messageId: "offline-msg" }
const reply = { ...handle, status: "completed", returnContractStatus: "satisfied",
  expectedAction: "p4finish", completedAction: "p4finish" }
const stored = { slug, handle }
function context(overrides = {}) {
  return { slug, viewer, agent: { status: async id => {
    assert.equal(id, handle.taskId)
    return { ...reply, ...overrides }
  } } }
}

test("owner, private space and delegation are distinct checks", () => {
  assert.ok(ownerScope(context(), slug))
  assert.ok(ownerScope({ slug, viewer: { ...viewer, delegate: "agent" } }, slug))
  assert.ok(!ownerScope({ slug }, slug))
  for (const diff of [{ isOwner: false }, { source: "peer" }, { authenticated: false },
    { spaceSlug: "other" }, { delegate: "schedule" }, { onBehalfOf: {} }, { userId: "other" }])
    assert.ok(!ownerScope({ slug, viewer: { ...viewer, ...diff } }, slug))
})

test("task, agent, message and callback contract must agree", async () => {
  assert.equal(await hostCheck(context(), stored), "matched")
  for (const k of ["taskId", "agentId", "messageId", "expectedAction", "completedAction",
    "returnContractStatus"]) {
    assert.equal(await hostCheck(context({ [k]: "other" }), stored), "mismatch")
    assert.equal(await hostCheck(context({ [k]: undefined }), stored), "unverified")
  }
})

test("missing handle, cross-space, failure and not found never complete", async () => {
  for (const data of [{}, { slug, handle: { ok: true } }, { ...stored, slug: "other" }])
    assert.equal(await hostCheck(context(), data), "unverified")
  const ctx = context()
  ctx.agent.status = async () => { throw new Error("synthetic") }
  assert.equal(await hostCheck(ctx, stored), "unverified")
  for (const [status, result] of [["failed", "failed"], ["running", "pending"],
    ["queued", "pending"], ["not_found", "unverified"]])
    assert.equal(await hostCheck(context({ status }), stored), result)
})

const ticket = crypto.randomUUID()
const input = { ticket, receipt: crypto.randomUUID(), code: "23YDC" }
const H = await sha256(crypto.randomUUID())
const expected = await sha256([H, input.receipt, input.code].join("|"))
const commitment = { start: 1, H, ticket, expected }

test("wrong ticket has no effect, parallel finish resolves once", async () => {
  const receive = simulationReceiver(commitment)
  assert.equal(await receive({ ...input, ticket: crypto.randomUUID() }, 2), "wrong_ticket")
  const answers = await Promise.all([receive(input, 3), receive(input, 3)])
  assert.deepEqual(answers.sort(), ["expired_or_used", "matched"])
})

test("wrong receipt, code, grant commitment, or user-provided identity fails closed", async () => {
  for (const patch of [{ receipt: crypto.randomUUID() }, { code: "23YCD" }, { taskId: "forged" }]) {
    const receive = simulationReceiver(commitment)
    assert.equal(await receive({ ...input, ...patch }, 2), "invalid")
    assert.equal(await receive(input, 3), "expired_or_used")
  }
  const other = simulationReceiver({ ...commitment, H: await sha256(crypto.randomUUID()) })
  assert.equal(await other(input, 2), "invalid")
})

test("expiry boundary includes the last millisecond only", async () => {
  assert.equal(await simulationReceiver(commitment)(input, 240000), "matched")
  assert.equal(await simulationReceiver(commitment)(input, 240001), "expired_or_used")
  assert.equal(await simulationReceiver(commitment)(input, 0), "expired_or_used")
})
