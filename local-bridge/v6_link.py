"""One-shot synthetic traffic via the official Gadget LinkSession. No HTTP listener."""
import asyncio
import logging
import os
import ssl
import sys
import types
import v6_direct as direct
import v6_vault as vault


def sdk():
    # Isolated command process. The Linux SDK's config imports fcntl.
    # Only replace the custom-host opt-in. No Linux service, file tools or executor.
    if "musegadget.config" not in sys.modules:
        config=types.ModuleType("musegadget.config")
        config.custom_server_hosts=lambda:False
        sys.modules[config.__name__]=config
    import certifi
    vault.clean_environment()
    os.environ["SSL_CERT_FILE"]=certifi.where()
    os.environ["SSL_CERT_DIR"]=""
    from musegadget import link_client, muse_api, tls, server_hosts
    ctx=tls.client_context()
    if (ctx.verify_mode!=ssl.CERT_REQUIRED or not ctx.check_hostname or
            not ctx.get_ca_certs() or server_hosts.noise_host("")!=vault.HOST or
            muse_api.api_root()!=vault.API or server_hosts.config.custom_server_hosts()):
        raise RuntimeError("unsafe configuration")
    return link_client,muse_api


def describe(link,node):
    class WindowsDevice(link.DeviceDescription):
        def register_params(self):
            return dict(super().register_params(),platform="windows")
    return WindowsDevice(node_id=node,display_name="Alpha Simulation",version="6.0",
        model_id="alpha-simulation",model_name="Alpha Simulation",commands=direct.specs())


def reserve(path):
    with path.open("xb") as f:
        f.write(b"reserved\n")
        f.flush()
        os.fsync(f.fileno())


def confirmed(reply):
    return (type(reply) is dict and reply.get("ok") is True
        and type(reply.get("status")) is int and 200<=reply["status"]<300
        and type(reply.get("response")) is dict)


def session_type(link):
    class TestSession(link.LinkSession):
        # This demo has no use for the account display name.
        async def _read_muse_name(self):
            return None

        async def _invoke(self,message):
            if "params" in message and type(message["params"]) is not dict:
                message=dict(message,params={"invalid":True})
            await super()._invoke(message)

        async def send(self,message):
            await super().send(message)
            if (message.get("method")=="link.result" and message.get("ok") is True and
                    "categories" in (message.get("payload") or {})):
                self.returned.set()
    return TestSession


async def exchange(record,sim,link,vm_token,folder,wait_seconds=55):
    stop=asyncio.Event()
    revoked=folder/"revoked.flag"
    reserved=folder/"notice.once"
    def unpair():
        sim.set_online(False)
        stop.set()
        revoked.touch(exist_ok=True)
    def owned():
        return not stop.is_set() and not revoked.exists()
    if not owned() or reserved.exists():
        return "LOCKED"
    conn=session_type(link)(noise_host=vault.HOST,vm_id=record["vm"],
        vm_auth_token=vm_token,device=describe(link,record["node"]),
        run_command=sim.invoke,register_device=True,owner_guard=owned,on_unpaired=unpair)
    conn.returned=asyncio.Event()
    running=asyncio.create_task(conn.run(stop))
    try:
        await conn.wait_registered(timeout=23)
        if not owned() or running.done() or not conn.registered.is_set():
            return "NOT_REGISTERED"
        print("REGISTERED",flush=True)
        sim.set_online(True)
        text=sim.claim_notice()
        if not text or not owned():
            return "NO_NOTICE"
        reserve(reserved)
        try:
            reply=await asyncio.wait_for(conn.send_chat(text,session_id=record["session"]),30)
        except Exception:
            return "SEND_UNCONFIRMED"
        if not confirmed(reply):
            return "SEND_UNCONFIRMED"
        print("NOTICE_ACK",flush=True)
        end=asyncio.get_running_loop().time()+wait_seconds
        while owned() and not running.done():
            if conn.returned.is_set() and sim.queried.is_set():
                return "QUERY_RETURNED"
            if asyncio.get_running_loop().time()>=end:
                break
            await asyncio.sleep(.15)
        return "NOTICE_ACK_ONLY" if owned() else "REVOKED"
    finally:
        sim.set_online(False)
        stop.set()
        try:
            await asyncio.wait_for(running,5)
        except Exception:
            pass


async def test_muse():
    logging.disable(logging.CRITICAL)
    vault.private_dir()
    if any((vault.PRIVATE/name).exists() for name in ("notice.once","revoked.flag")):
        return "LOCKED"
    record=vault.load()
    link,api=sdk()
    vms,status=await asyncio.to_thread(api.fetch_vms_with_status,record["access"],vault.API)
    if status!=200:
        return "AUTH_NOT_CONFIRMED"
    vm=vault.select(vms,record["vm"],api.vm_session_id)
    if not vm.get("vm_auth_token"):
        return "NO_VM_TOKEN"
    print("VM_VERIFIED",flush=True)
    return await exchange(record,direct.sample(),link,vm["vm_auth_token"],vault.PRIVATE)
