"""Test-only worker. No socket, pairing, credentials, disk storage or live Alpha."""
import asyncio
import json
import socket
import sys
from pathlib import Path
from unittest.mock import patch, AsyncMock, Mock
from uuid import UUID

if not (sys.flags.isolated and sys.dont_write_bytecode and __debug__):
    raise SystemExit("Use python -I -B")
attempts = []

def offline(event, args):
    if event in ("socket.connect", "socket.sendto", "socket.getaddrinfo",
                 "socket.gethostbyname", "socket.gethostbyaddr", "socket.bind"):
        if event in ("socket.bind", "socket.connect") and isinstance(args[1], tuple) and \
                args[1][0]=="127.0.0.1" and sys._getframe(1).f_code is getattr(socket.socketpair,"__code__",None):
            if event=="socket.bind" and args[1][1]==0:
                return
            if event=="socket.connect" and args[1]==sys._getframe(1).f_locals["lsock"].getsockname():
                return
        attempts.append(event)
        raise RuntimeError("offline only")

sys.addaudithook(offline)
sys.path.insert(0, str(Path(sys.argv[1]).resolve(strict=True)))
from test_v61 import Scenarios
from release_sdk_checks import LinkTests

async def run():
    message=json.loads(sys.stdin.read(256))
    assert set(message)=={"request","mode"}
    assert str(UUID(message["request"],version=4))==message["request"]
    mode=message["mode"]
    assert mode in ("done","ignored","cancelled")
    mock=Scenarios()
    mock.setUp()
    approval=Mock(return_value=True)
    link=LinkTests()
    link.setUp()
    link.tools=mock.space(approval)
    link.src=mock.s
    mock.add("模拟隐私样本 明天下午三点开组会")
    async def transport(c,stop):
        link.register(c)
        await asyncio.to_thread(link.tools.online.wait,1)
        assert link.tools.online.is_set()
        async def command(name,params,ok=True):
            before=c.send.await_count
            key="lab-"+str(before)
            await c._invoke({"id":key,"command":name,"params":params,"timeout_ms":35000})
            assert c.send.await_count==before+1
            r=c.send.await_args.args[0]
            assert r["id"]==key and r["ok"] is ok
            assert not any(s in str(r) for s in ("模拟隐私样本","fake-room","明天下午"))
            return r.get("payload")
        try:
            assert (await command("alpha.ping",{}))["online"]
            assert (await command("alpha.space",{"view":"status"}))["online"]
            for view in ("week","today"):
                data=await command("alpha.space",{"view":view})
                assert len(data["items"])==1
            ref=data["items"][0]["ref"]
            await command("alpha.mark",{"ref":ref,"mode":"delete"},False)
            approval.return_value=False
            await command("alpha.mark",{"ref":ref,"mode":mode},False)
            assert mock.d.items()[0]["state"]=="pending"
            approval.return_value=True
            assert await command("alpha.mark",{"ref":ref,"mode":mode})=={"ref":ref,"state":mode}
            check=await command("alpha.space",{"view":"today"})
            assert check["items"][0]["state"]==mode and mock.open().items()[0]["state"]==mode
            assert approval.call_count==6
        finally:
            mock.s.stop.set()
    post=AsyncMock()
    with patch.object(link.link.LinkSession,"run",transport), \
         patch.object(link.link.LinkSession,"send_chat",post), \
         patch.object(link.link.LinkSession,"send",AsyncMock()):
        import release_runtime as rt
        await asyncio.wait_for(rt.connected(link.link,link.rec,"fake",link.tools,link.store,
                                           False,period=.005),4)
    post.assert_not_called()
    assert not attempts
    print(json.dumps({"request":message["request"],"state":mode,"blocked":len(attempts)}))

asyncio.run(run())
