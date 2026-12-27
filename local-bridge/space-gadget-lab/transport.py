"""Short-lived Gadget transport for the approved fixture. There is no CLI that connects."""
import sys

if __name__ == "__main__":
    print("OFFLINE | no device registered")
    sys.exit(0)

import asyncio
from dataclasses import replace
import time

from fixture import MARK, PLAN, READ, Trial, advertised, require
import v6_link
import v6_vault as vault


def describe(link, node):
    device = replace(v6_link.describe(link, node), commands=advertised(), guide=None)
    spec = device.register_params()
    require(spec["display_name"] == "Alpha Simulation" and not spec["is_wakeup_supported"])
    require(set(spec["commands_v2"]) == {READ, MARK})
    return device


def fields(message):
    """Presence only. No identifiers retained. Never treat params or field names as identity."""
    return {
        "task_field": any(k in message for k in ("taskId", "task_id", "runId", "run_id")),
        "source_field": any(k in message for k in (
            "source", "agentId", "agent_id", "caller", "callerId", "caller_id",
            "spaceSlug", "space_slug", "context", "metadata")),
        "other_field": bool(message.keys() - {
            "type", "id", "method", "command", "params", "timeout_ms", "timestamp"}),
    }


async def serve(link, record, bearer, commitment, ready, *, allowed, clock=time.monotonic):
    """Register once. ready receives a public digest only. There is no reconnect or retry."""
    vault.validate(record)
    require(type(bearer) is str and bool(bearer) and allowed())
    stop = asyncio.Event()
    stats = dict(requests=0, sends=0, task_field=0, source_field=0, other_field=0,
                 digest_checked=False, transport="waiting")

    def permitted():
        return not stop.is_set() and allowed()

    trial = Trial(commitment, owned=permitted, clock=clock)

    def terminate(reason):
        stop.set()
        trial.close(reason)

    class Isolated(link.LinkSession):
        busy = False
        pending = False
        native_task = None

        def _handle(self, message):
            # Reserve the single slot synchronously, before the SDK schedules its coroutine.
            if message.get("method") == "link.invoke":
                if self.pending or stop.is_set():
                    terminate("refused")
                    return
                self.pending = True
            return super()._handle(message)

        async def _read_muse_name(self):
            return None

        async def _invoke(self, message):
            # Reject parallel work before it can be queued on the SDK executor.
            if (self.busy or not permitted() or not self.registered.is_set()
                    or not trial.active() or stats["requests"] >= len(PLAN)
                    or not message.get("id") or message.get("method") != "link.invoke"
                    or type(message.get("params")) is not dict
                    or message.get("command") != PLAN[stats["sends"]][0]):
                terminate("refused")
                return
            timeout = message.get("timeout_ms")
            if timeout is not None and (type(timeout) is not int or timeout <= 0):
                terminate("refused")
                return
            # Only compare an explicit transport-level task field, never a tool argument.
            # Consistency alone is not host authentication. Drop the value on disconnect.
            task_keys = [k for k in ("taskId", "task_id") if k in message]
            tid = message[task_keys[0]] if task_keys else None
            if task_keys and (len(task_keys) != 1 or type(tid) is not str or not 0 < len(tid) <= 160):
                terminate("refused")
                return
            if stats["requests"] and tid != self.native_task:
                terminate("mixed_origin")
                return
            self.native_task = tid
            self.busy = True
            stats["requests"] += 1
            for flag, present in fields(message).items():
                stats[flag] += int(present)
            try:
                await super()._invoke(message)
            finally:
                self.busy = False
                self.pending = False
                if stats["requests"] != stats["sends"]:
                    terminate("not_sent")

        async def send(self, message):
            if message.get("method") != "link.result":
                return await super().send(message)
            if (not permitted() or not self.registered.is_set() or trial.deadline is None
                    or clock() >= trial.deadline or message.get("ok") is not True
                    or trial.progress != stats["sends"] + 1):
                terminate("not_sent")
                return
            if trial.progress == len(PLAN):
                if not trial.match(message.get("payload")):
                    terminate("mismatch")
                    return
                stats["digest_checked"] = True
            try:
                await asyncio.wait_for(super().send(message), min(8, trial.deadline-clock()))
            except Exception:
                stats["transport"] = "uncertain"
                terminate("not_sent")
                return
            stats["sends"] += 1
            if stats["sends"] == len(PLAN):
                stats["transport"] = "sent"
                stop.set()

    session = Isolated(noise_host=vault.HOST, vm_id=record["vm"], vm_auth_token=bearer,
                       device=describe(link, record["node"]), run_command=trial.invoke,
                       owner_guard=permitted, on_unpaired=lambda: terminate("revoked"),
                       register_device=True)
    running = asyncio.create_task(session.run(stop))
    try:
        await session.wait_registered(timeout=23)
        require(not running.done() and permitted() and session.registered.is_set())
        expected = trial.arm()
        stats["transport"] = "registered"
        ready(expected)
        while permitted() and session.registered.is_set() and not running.done():
            if clock() >= trial.deadline:
                terminate("expired")
                break
            await asyncio.sleep(0.05)
    finally:
        terminate("closed")
        try:
            await asyncio.wait_for(running, 5)
        finally:
            stats["task_consistent"] = bool(session.native_task and stats["sends"] == len(PLAN))
            session.native_task = None
            stats["closed"] = running.done()
            stats["accepted"] = trial.progress
            stats["reads"] = sum(name == READ for name, _ in PLAN[:trial.progress])
            stats["marks"] = trial.progress - stats["reads"]
            stats["device"] = trial.terminal
    return stats
