"""Isolated synthetic Gadget. Running without an explicit arm option is inert."""
import asyncio
from dataclasses import replace
import hashlib
import hmac
import json
import logging
from pathlib import Path
import sys
from threading import Lock
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import v6_link
import v6_vault as vault

COMMAND = "lab.probe"
TTL = 120
SPEC = {
    "description": "Return one synthetic lab receipt for the current challenge only.",
    "required": {"request": {"type": "string", "description": "Exact lab challenge UUID."}},
    "optional": {},
}


def digest(request, receipt):
    return hashlib.sha256(f"space-lab-v1|{request}|{receipt}".encode("ascii")).hexdigest()


def verify(public, payload):
    """Check the binding only. The receiving job must also enforce time and single use."""
    try:
        if type(payload) is not dict or set(payload) != {"request", "receipt"}:
            return False
        for val in payload.values():
            if type(val) is not str or len(val) != 36 or str(uuid.UUID(val, version=4)) != val:
                return False
        return (payload["request"] == public["request"] and
                hmac.compare_digest(public["sha256"], digest(**payload)))
    except (KeyError, ValueError, TypeError):
        return False


class Probe:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = Lock()
        self.issued = False
        self.closed = False
        self.deadline = 0
        self.request = self.receipt = None

    def arm(self):
        with self.lock:
            if self.request or self.closed:
                raise RuntimeError("already used")
            self.request, self.receipt = str(uuid.uuid4()), str(uuid.uuid4())
            self.deadline = self.clock() + TTL
            return {"request": self.request, "sha256": digest(self.request, self.receipt)}

    def close(self):
        with self.lock:
            self.closed = True
            self.receipt = None

    def invoke(self, command, params, timeout_ms=None):
        with self.lock:
            if (self.closed or not self.request or self.issued or self.clock() >= self.deadline
                    or command != COMMAND or type(params) is not dict
                    or params != {"request": self.request}):
                return {"ok": False, "error": "refused"}
            self.issued = True
            payload = {"request": self.request, "receipt": self.receipt}
            self.receipt = None
            return {"ok": True, "payload": payload}


def describe(link, node):
    return replace(v6_link.describe(link, node), commands={COMMAND: SPEC}, guide=None)


async def serve(link, record, bearer, report, *, clock=time.monotonic, allowed=lambda: True):
    """One registration, one challenge, no subscription, notice or reconnect."""
    vault.validate(record)
    if not bearer or not allowed():
        return "BLOCKED"
    probe = Probe(clock)
    stop, sent = asyncio.Event(), asyncio.Event()

    def revoked():
        probe.close()
        stop.set()

    def owned():
        return not stop.is_set() and allowed()

    class Session(link.LinkSession):
        async def _read_muse_name(self):
            return None

        async def send(self, message):
            success = (message.get("method") == "link.result" and message.get("ok") is True)
            if success and (not owned() or clock() >= probe.deadline):
                return
            try:
                await super().send(message)
            except (OSError, TimeoutError):
                stop.set()
                return
            if success:
                sent.set()

    session = Session(noise_host=vault.HOST, vm_id=record["vm"], vm_auth_token=bearer,
                      device=describe(link, record["node"]), run_command=probe.invoke,
                      owner_guard=owned, on_unpaired=revoked, register_device=True)
    running = asyncio.create_task(session.run(stop))
    try:
        await session.wait_registered(timeout=23)
        if running.done() or not owned() or not session.registered.is_set():
            return "NOT_REGISTERED"
        public = probe.arm()
        report(dict(public, ttl_s=TTL, armed_unix=int(time.time())))
        while owned() and clock() < probe.deadline:
            if sent.is_set():
                report({"sent_unix": int(time.time())})
                return "RESULT_SENT_UNCONFIRMED"
            if running.done() or not session.registered.is_set():
                break
            await asyncio.sleep(0.1)
        return "UNCONFIRMED" if probe.issued else "NO_PROOF"
    finally:
        revoked()
        await asyncio.wait_for(running, 5)


def local_ok():
    return ((vault.PRIVATE / "notice.once").is_file() and
            not (vault.PRIVATE / "revoked.flag").exists())


def run_once():
    if not sys.flags.isolated or not sys.dont_write_bytecode or not local_ok():
        return "BLOCKED"
    link, api = v6_link.sdk()
    record = vault.load()
    vms, status = api.fetch_vms_with_status(record["access"], vault.API)
    if status != 200:
        return "AUTH_UNCONFIRMED"
    vm = vault.select(vms, record["vm"], api.vm_session_id)
    bearer = vm.get("vm_auth_token")
    if type(bearer) is not str or not bearer:
        return "NO_ROUTE"
    return asyncio.run(serve(link, record, bearer,
                             lambda meta: print(json.dumps(meta), flush=True), allowed=local_ok))


if __name__ == "__main__":
    if sys.argv[1:] != ["--arm-v6-simulation-once"]:
        print("OFFLINE | not armed")
        sys.exit(0)
    logging.disable(logging.CRITICAL)
    try:
        result = run_once()
    except (Exception, KeyboardInterrupt):
        result = "STOPPED_UNCONFIRMED"
    print(result)
    sys.exit(0 if result == "RESULT_SENT_UNCONFIRMED" else 1)
