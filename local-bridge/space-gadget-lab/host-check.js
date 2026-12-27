// Offline reference for a private Space backend. Inputs marked "stored" must come
// from a server-only record, never from page parameters or the agent's response.
const present = (s) => typeof s === "string" && s.length > 0 && s.trim() === s
const ids = ["taskId", "agentId", "messageId"]
const digest = (s) => typeof s === "string" && s.length === 64 && /^[a-f0-9]+$/.test(s)
const uuid = (s) => typeof s === "string" && s.length === 36 &&
  /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(s)

// This predicate alone cannot distinguish the owner's different chat sessions.
export function ownerScope(ctx, slug) {
  const v = ctx?.viewer
  return present(slug) && ctx?.slug === slug && v?.spaceSlug === slug &&
    v.source === "local" && v.authenticated === true && v.isOwner === true &&
    present(v.userId) && v.userId === v.ownerUserId && v.onBehalfOf === undefined &&
    (v.delegate === undefined || v.delegate === "agent")
}

export async function sha256(s) {
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s))
  return Array.from(new Uint8Array(bytes), x => x.toString(16).padStart(2, "0")).join("")
}

// A single-use receiver. To deploy with durable state, claim the ticket using
// a conditional write first. A process-local closure cannot replace that write.
export function simulationReceiver(stored) {
  let pending = { ...stored }
  return async (input, now) => {
    const state = pending
    if (!state || !Number.isSafeInteger(now) || !Number.isSafeInteger(state.start) ||
        now < state.start || now - state.start >= 240_000) {
      pending = undefined
      return "expired_or_used"
    }
    if (!uuid(state.ticket) || input?.ticket !== state.ticket) return "wrong_ticket"
    pending = undefined
    if (Object.keys(input).sort().join("|") !== "code|receipt|ticket" ||
        !uuid(input.receipt) || typeof input.code !== "string" || input.code.length !== 5 ||
        !/^[0-9]{2}[YN][DC]{2}$/.test(input.code) ||
        !digest(state.H) || !digest(state.expected)) return "invalid"
    const actual = await sha256([state.H, input.receipt, input.code].join("|"))
    return actual === state.expected ? "matched" : "invalid"
  }
}

// Only the trusted host handle is used to look up the task. Never expose it to a browser.
// This authenticates the expected callback at the task level, not individual invocations.
export async function hostCheck(ctx, stored) {
  const h = stored?.handle
  if (!present(stored?.slug) || stored.slug !== ctx?.slug || h?.ok !== true ||
      !ids.every(k => present(h[k])) || typeof ctx?.agent?.status !== "function")
    return "unverified"
  let s
  try {
    s = await ctx.agent.status(h.taskId)
  } catch {
    return "unverified"
  }
  if (!s || s.status === "not_found") return "unverified"
  if (ids.some(k => present(s[k]) && s[k] !== h[k])) return "mismatch"
  if (s.status === "queued" || s.status === "running") return "pending"
  if (s.status === "failed") return "failed"
  if (!ids.every(k => present(s[k])) || s.status !== "completed" ||
      ![s.expectedAction, s.completedAction, s.returnContractStatus].every(present))
    return "unverified"
  return s.returnContractStatus === "satisfied" &&
    s.expectedAction === "p4finish" && s.completedAction === "p4finish" ? "matched" : "mismatch"
}
