"""One isolated, local OpenVINO worker. Only plain text crosses the private pipes."""
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading

ROOT = Path(r"D:\MuseBridge\outputs\data\muse-pii-qwen-08b")
PYTHON = ROOT/"python"/"cpython-3.12-windows-x86_64-none"/"python.exe"
MODEL = "onw-safety4"
PROMPT_SHA = "faf4289c9a635a7aac3eafe4bd637ca2170baa54141ec76132fc1082e67bcfbc"
FRAME = 65536


class Unavailable(RuntimeError):
    """No verified result. Leave this item pending."""


def environment():
    env = {k:v for k,v in os.environ.items() if k.upper() in
           {"SYSTEMROOT","WINDIR","PROGRAMFILES","PROGRAMFILES(X86)","PROGRAMDATA",
            "COMMONPROGRAMFILES","USERPROFILE","LOCALAPPDATA","APPDATA","NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE","SYSTEMDRIVE","COMSPEC"}}
    env.update(PATH=os.path.join(env.get("SystemRoot",env.get("SYSTEMROOT",r"C:\Windows")),"System32"),
               TMP=str(ROOT/"tmp"),TEMP=str(ROOT/"tmp"),ONW_HOME=str(ROOT/"onw-home"),
               XDG_CACHE_HOME=str(ROOT/"cache"),HF_HOME=str(ROOT/"hf"),HF_HUB_OFFLINE="1",
               HF_HUB_DISABLE_TELEMETRY="1",TRANSFORMERS_OFFLINE="1",TOKENIZERS_PARALLELISM="false",
               OPENVINO_TELEMETRY_DISABLED="1",ONW_CACHE_PRUNE="0",ONW_NPUKIT="0",ONW_NPUW="0",
               ONW_ECOQOS="1",ONW_TURBO="0",ONW_FULL_SPEED="0",ONW_COMPILE_JOBS="1",
               ONW_FUSED_JOBS="1",ONW_FUSED_BG="0",OMP_NUM_THREADS="4")
    return env


class LocalWorker:
    """All calls come from the preprocessing lane, never the connector's event loop."""
    def __init__(self):
        self.proc = None
        self.closed = False
        self.lock = threading.Lock()
        self.serial = threading.Lock()
        self.device = None

    def _start(self):
        with self.lock:
            if self.closed:
                raise Unavailable("closed")
            if self.proc is not None and self.proc.poll() is not None:
                old,self.proc = self.proc,None
                for pipe in (old.stdin,old.stdout):
                    try:
                        pipe.close()
                    except OSError:
                        pass
            if self.proc is None:
                self.device = None
                # Target the interpreter directly. Killing a Windows venv launcher
                # alone could leave the actual child and both pipes running.
                self.proc = subprocess.Popen(
                    [str(PYTHON),"-I","-S","-B","-X","utf8",
                     str(Path(__file__).resolve()),"--filter"],
                    cwd=ROOT,env=environment(),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
            return self.proc

    @staticmethod
    def _exchange(proc, packet, reply):
        try:
            proc.stdin.write(packet)
            proc.stdin.flush()
            response = proc.stdout.readline(FRAME)
            if response.endswith(b"\n") and len(response)<FRAME:
                reply.put(json.loads(response))
                return
        except (ValueError, OSError, RecursionError):
            pass
        reply.put(None)

    def _stop(self, permanent):
        with self.lock:
            if permanent:
                self.closed = True
            proc,self.proc = self.proc,None
            self.device = None
        if proc is not None:
            try:
                if proc.poll() is None:
                    if permanent:
                        try:
                            proc.stdin.close()
                            proc.wait(2)
                        except (OSError,subprocess.TimeoutExpired):
                            pass
                    if proc.poll() is None:
                        proc.terminate()
                        proc.wait(5)
            finally:
                for pipe in (proc.stdin,proc.stdout):
                    try:
                        pipe.close()
                    except OSError:
                        pass

    def __call__(self, text, *, guard=None):
        if type(text) is not str or not 0<len(text)<=4096:
            raise Unavailable("input")
        if guard is not None and (type(guard) is not str or not 0<len(guard)<=4096):
            raise Unavailable("guard input")
        packet=json.dumps(text if guard is None else [text,guard],ensure_ascii=False).encode("utf-8")+b"\n"
        if len(packet)>=FRAME:
            raise Unavailable("input frame")
        with self.serial:
            try:
                proc=self._start()
                reply=queue.Queue(maxsize=1)
                io=threading.Thread(target=self._exchange,args=(proc,packet,reply),daemon=True)
                io.start()
                result=reply.get(timeout=max(600 if not self.device else 90,len(text)//10))
                if (type(result) is not dict or result.get("device")!="NPU.0"
                        or type(result.get("chunks")) is not list or self.closed):
                    raise Unavailable("protocol")
                self.device=result["device"]
                chunks=result["chunks"]
                if guard is not None and "guard" not in result:
                    raise Unavailable("guard protocol")
            except (OSError,ValueError,queue.Empty,RuntimeError,subprocess.SubprocessError):
                self._stop(False)
                raise Unavailable("model") from None
            if not chunks:
                if result.get("failure") in ("empty","unfinished","nonfinite","prefix","no boundary"):
                    raise Unavailable(result["failure"])
                raise Unavailable("unverified")
            return chunks if guard is None else (chunks,result["guard"])

    def close(self):
        self._stop(True)


def split_point(text):
    mid=len(text)//2
    cuts=[m.end() for m in re.finditer(r"[。？！；!?\n]|[，,]\s*",text)
          if len(text)//4<m.end()<3*len(text)//4]
    if cuts:
        return min(cuts,key=lambda v:abs(v-mid))
    # Do not cut through a contiguous token, e-mail address or URL.
    for distance in range(mid):
        for n in (mid-distance,mid+distance):
            if not 0<n<len(text):
                continue
            if not all(c.isascii() and not c.isspace() for c in text[n-1:n+1]):
                return n
    raise Unavailable("no boundary")


def offline_probe(runtime, core, cache):
    """ONW 3.21.1 cold compilation inside our disposable, network-free worker."""
    def compile_segment(d, name, cfg, npuw, T, export=None, ring=None):
        import io
        import tempfile
        folder=ROOT/MODEL
        if (Path(d)!=folder or npuw or T!=1024 or
                not re.fullmatch(r"seg0[0-3]_S[14]\.xml",name) or not export):
            raise Unavailable("compile request")
        target=Path(export)
        parent=Path(cache)/"onw_blobs"
        if (target.parent!=parent or parent.resolve()!=parent or
                not re.fullmatch(re.escape(Path(name).stem)+r"-[0-9a-f]{16}\.blob",target.name)):
            raise Unavailable("compile cache")
        raw=(folder/"engine.json").read_bytes()
        if hashlib.sha256(raw).hexdigest()!="d4b13e979b6a6e5209d278a578c4e6e2c20a6e4da7a57a4443aac6624f0913d9":
            raise Unavailable("compile revision")
        from onw import paged
        meta=json.loads(raw)
        segment=meta["segments"][name]
        bins={}
        graph=runtime.read_segment(core,d,name,segment,False,bins,T,meta["T"])
        paged.host_rope(graph)
        if ring:
            graph.reshape(runtime.ring_shapes(graph,int(ring),segment["S"]))
        compiled=core.compile_model(graph,"NPU",cfg)
        out=io.BytesIO()
        compiled.export_model(out)
        if not out.getbuffer().nbytes:
            raise Unavailable("empty compile")
        parent.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=parent,suffix=".tmp",delete=False) as tmp:
            tmp.write(out.getbuffer())
        os.replace(tmp.name,target)
        return True
    return compile_segment


def load_model():
    # Both the runtime sources and the encoder are pinned local dependencies.
    sys.path.insert(0,str(ROOT/"onw-inspect"))
    import onw
    from onw import runtime
    from tokenizers import Tokenizer
    import openvino as ov
    import numpy as np

    class NpuCore(ov.Core):
        count = 0
        def check(self, compiled):
            if list(compiled.get_property("EXECUTION_DEVICES"))!=["NPU.0"]:
                raise Unavailable("device")
            self.count+=1
            return compiled
        def compile_model(self,*a,**kw):
            return self.check(super().compile_model(*a,**kw))
        def import_model(self,*a,**kw):
            return self.check(super().import_model(*a,**kw))

    card=(ROOT/"pii"/"README.md").read_text(encoding="utf8")
    prompt=re.search(r'SYSTEM_PROMPT\s*=\s*"""(.*?)"""',card,re.S)[1]
    if hashlib.sha256(prompt.encode()).hexdigest()!=PROMPT_SHA or onw.__version__!="3.21.1":
        raise Unavailable("version")
    tok=Tokenizer.from_file(str(ROOT/"pii"/"tokenizer.json"))
    core=NpuCore()
    cache=str(ROOT/("compiled-"+MODEL))
    # A fresh ONW cache normally starts a compiler subprocess. Keep the same
    # offline audit hook and actual NPU device check on cold and warm starts.
    original=runtime._probe
    runtime._probe=offline_probe(runtime,core,cache)
    try:
        model=runtime.SegmentedModel(core,str(ROOT/MODEL),"NPU",
                                     config={"CACHE_DIR":cache},npuw_off=True)
    finally:
        runtime._probe=original
    if not core.count or model.T<1024 or model.S!=4:
        raise Unavailable("shape")
    prefix="<|im_start|>system\n"+prompt+"<|im_end|>\n"
    start=tok.encode(prefix).ids
    def feed(ids, last=True):
        for i in range(0,len(ids),model.S):
            logits=model.step(ids[i:i+model.S],want_logits=last and i+model.S>=len(ids))
        if last:
            return logits[-1]
    model.reset()
    feed(start,False)
    snap=model.snapshot()

    def forward(text):
        full=prefix+"<|im_start|>user\n"+text+"<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
        ids=tok.encode(full).ids
        if ids[:len(start)]!=start:
            raise Unavailable("prefix")
        if len(ids)+(len(ids)-len(start))+64>1024:
            n=split_point(text)
            return forward(text[:n])+forward(text[n:])
        model.restore(snap)
        logits=feed(ids[len(start):])
        out=[]
        # Speculative copies are verified token by token against the target model.
        # No draft model, sampling, or unverified suffix enters the projection.
        copy=tok.encode(text).ids
        limit=min(2*(len(ids)-len(start))+48,1024-len(ids))
        while len(out)<limit:
            if not np.isfinite(logits).all():
                raise Unavailable("nonfinite")
            t=int(np.argmax(logits))
            if t in (248044,248046):
                if not out:
                    raise Unavailable("empty")
                return [[len(text),tok.decode(out)]]
            proposed=[t]
            if copy and copy[len(out)]==t:
                proposed=copy[len(out):min(len(out)+model.S,limit)]
            else:
                copy=[]
            votes=model.step(proposed)
            keep=1
            while keep<len(proposed):
                if not np.isfinite(votes[keep-1]).all():
                    raise Unavailable("nonfinite")
                if proposed[keep]!=int(np.argmax(votes[keep-1])):
                    break
                keep+=1
            out.extend(proposed[:keep])
            if keep<len(proposed) and not model.truncate(keep):
                votes=model.step(proposed[:keep])
            logits=votes[keep-1]
            if len(out)>=len(copy):
                copy=[]
        raise Unavailable("unfinished")
    return model,forward


def main():
    if (sys.argv[1:]!=["--filter"] or not sys.flags.isolated or not sys.dont_write_bytecode
            or not sys.flags.no_site or Path(sys.executable).resolve()!=PYTHON.resolve()):
        return 2
    sys.path.append(str(ROOT/"env"/"Lib"/"site-packages"))
    # Redirect library diagnostics before importing the local inference stack.
    channel=os.fdopen(os.dup(sys.stdout.fileno()),"wb",buffering=0)
    os.dup2(sys.stderr.fileno(),sys.stdout.fileno())
    def offline(event,args):
        if event.startswith("socket.") or event in ("os.system","os.startfile","subprocess.Popen"):
            raise PermissionError("offline")
    sys.addaudithook(offline)
    model,forward=load_model()
    # Fixed sibling module, no web client, plugin search or shared Magpie cache.
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from v14_guard import Guard, REVISION
    folder=ROOT/"guard-model"/REVISION[:12]
    detector=None
    retry_at=0.0
    import time
    try:
        while True:
            packet=sys.stdin.buffer.readline(FRAME)
            if not packet:
                return 0
            if len(packet)>=FRAME or not packet.endswith(b"\n"):
                return 3
            text=json.loads(packet)
            query=None
            if type(text) is list:
                if len(text)!=2 or type(text[1]) is not str or not 0<len(text[1])<=4096:
                    return 3
                text,query=text
            if type(text) is not str or not 0<len(text)<=4096:
                return 3
            failure=None
            try:
                chunks=forward(text)
            except Unavailable as exc:
                # A malformed message cannot force the next one to reload the model.
                chunks=[]
                failure=str(exc)
            response=dict(device="NPU.0",chunks=chunks)
            if query is not None:
                response["guard"]=None
                try:
                    if detector is None and time.monotonic()>=retry_at:
                        detector=Guard(folder)
                    if detector is not None:
                        response["guard"]=detector.detect(query)
                except Exception:
                    # A broken optional model never supplies a clean verdict or bypasses Qwen.
                    if detector is None:
                        retry_at=time.monotonic()+300
            if failure in ("empty","unfinished","nonfinite","prefix","no boundary"):
                response["failure"]=failure
            data=json.dumps(response,ensure_ascii=False).encode("utf8")+b"\n"
            if len(data)>=FRAME:
                return 3
            channel.write(data)
            del packet,text,query,chunks,response,data
    finally:
        model.close()
        channel.close()


if __name__=="__main__":
    try:
        code=main()
    except Exception:
        code=3
    sys.exit(code)
