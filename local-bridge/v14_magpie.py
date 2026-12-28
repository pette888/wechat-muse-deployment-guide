"""Local Agent -> Magpie -> loopback Muse inbox. Only Muse's existing SDK reads the inbox."""
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import threading
import unicodedata
from v14_privacy import _card, _evidence, OMITTED

HOST, PORT = "127.0.0.1", 38173
VENDOR, MODEL = "muse-alpha-local", "wechat-review"
BASE = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home()/".config")/"magpie"
EXPECTED = dict(id=VENDOR, chat=f"http://{HOST}:{PORT}/v1", models=[MODEL],
                noStandIn=True, listOff=True, unlisted=True)
HEADERS = {"User-Agent":"Muse-Alpha-Bridge/1.0","Authorization":"Bearer magpie-muse-alpha-bridge",
           "Content-Type":"application/json"}


class Unavailable(RuntimeError):
    """No verified response. Leave this item pending."""


def check(ok):
    if not ok:
        raise Unavailable("magpie")


def policy():
    settings=json.loads((BASE/"settings.json").read_bytes())
    mode=settings.get("agentRedact",{}).get("muse-alpha-bridge")
    check(mode=="on" or (mode is None and settings.get("redact") is True and not settings.get("maskingOff")))
    check(not settings.get("redactRouteTo"))
    config=json.loads((BASE/"providers.json").read_bytes())
    entries=[p for p in config["providers"] if p["id"]==VENDOR]
    check(len(entries)==1)
    entry=entries[0]
    check(set(entry)<=set(EXPECTED)|{"name","key","edited"})
    check(all(entry.get(k)==v for k,v in EXPECTED.items()))
    check(VENDOR not in json.dumps(config.get("groups", [])))


def gateway(path, body=None, pin=None):
    conn=http.client.HTTPConnection(HOST,3425,timeout=15)
    try:
        headers=HEADERS.copy()
        if body is not None:
            check(pin and pin.startswith(VENDOR+"/"))
            headers["X-Magpie-Account"]=pin
        conn.request("GET" if body is None else "POST",path,body,headers)
        response=conn.getresponse()
        check(response.status==200)
        return json.loads(response.read(1024*1024))
    finally:
        conn.close()


def account():
    rows=[x for x in gateway("/v1/magpie/accounts")["data"] if x["provider"]==VENDOR]
    check(len(rows)==1 and rows[0]["on"] is True)
    pin=VENDOR+"/"+rows[0]["id"]
    check(rows[0]["pin"]==pin)
    return pin


class Inbox(HTTPServer):
    allow_reuse_address=False

    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        super().server_bind()

    def handle_error(self,*args):
        pass


class Receive(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(2)
        super().setup()

    def log_message(self,*args):
        pass

    def do_POST(self):
        size=int(self.headers.get("Content-Length","0"))
        check(0<size<=131072 and self.path=="/v1/chat/completions")
        data=json.loads(self.rfile.read(size))
        check(data["model"]==MODEL)
        tag,item=data["messages"]
        # Magpie may append placeholder instructions to the system message.
        note=tag["content"]
        check(tag["role"]=="system" and type(note) is str and
              note.partition("\n\n")[0]==self.server.tag["content"])
        check(item["role"]=="user")
        value=item["content"]
        check(type(value) is str and 0<len(value)<=32768 and self.server.value is None)
        self.server.value=value
        # Never reflect content. Magpie may restore any masks in its response.
        reply=json.dumps(dict(id="chatcmpl-bridge",object="chat.completion",model=MODEL,
            choices=[dict(index=0,message=dict(role="assistant",content=self.server.ack),
                          finish_reason="stop")])).encode()
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)


def exchange(text):
    policy()
    pin=account()
    with Inbox((HOST,PORT),Receive) as server:
        server.tag=dict(role="system",content="bridge "+" ".join(secrets.token_hex(16)))
        server.value=None
        server.ack=secrets.token_hex(16)
        body=json.dumps(dict(model=VENDOR+"/"+MODEL,
            messages=[server.tag,dict(role="user",content=text)]),ensure_ascii=False).encode()
        thread=threading.Thread(target=server.serve_forever,args=(.03,),daemon=True)
        thread.start()
        try:
            response=gateway("/v1/chat/completions",body,pin)
            check(response["choices"][0]["message"]["content"]==server.ack)
            check(server.value is not None)
            policy()
            return server.value
        finally:
            server.shutdown()
            thread.join()
            server.value=None


class BridgeAgent:
    magpie_online=False

    def __call__(self,text):
        check(type(text) is str)
        text=_card("".join(c for c in text if c in "\r\n\t" or
                           unicodedata.category(c) not in ("Cf","Cc","Cs")).strip())
        if not text:
            return ""
        try:
            if len(text)>4096:
                text=text[:2000]+OMITTED+text[-2000:]
            result=_evidence(exchange(text))
            self.magpie_online=True
            return result if len(result)<=4096 else result[:2000]+OMITTED+result[-2000:]
        except Exception:
            self.magpie_online=False
            raise Unavailable("magpie") from None

    def close(self):
        self.magpie_online=False
