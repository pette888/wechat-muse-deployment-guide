"""AstrLink Guard v0.1.3. Imported by the existing isolated worker only."""
import hashlib
import json
import stat

REVISION = "7216b6a3b897ef903d4b1ba367ae6fb95b0fa5e4"
FILES = {
    "model.onnx": "994d61395afadffd0b81aa94c95f9f7b6ba02e79771b6109a72eeb9b541c156d",
    "model.onnx_data": "2298b89ea747a212820abb81260027b2bc6383fa6615277e24546e535031b734",
    "config.json": "2c20003590d642e273c03c4c7c82d9849fa75f64bf29a71ec0a0c9a20ba4a150",
    "tokenizer.json": "0cf3b235ef125658015a6c8026a5fe6f28088bf825101a990ec18a10200feef4",
}
KIND = {"email":"private_email", "phone":"private_phone", "account":"account_number",
        "payment_card":"account_number", "ip_address":"secret", "url":"private_url",
        "common_secret":"secret", "private_address":"private_address",
        "private_date":"private_date", "private_person":"private_person"}


def verify(folder):
    # Reject redirection in any parent before opening an external ONNX data file.
    for part in (*reversed(folder.parents),folder):
        if (not part.is_dir() or part.is_symlink() or
                getattr(part.lstat(),"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("guard directory")
    for name, expected in FILES.items():
        path = folder / name
        if (not path.is_file() or path.is_symlink() or path.stat().st_nlink != 1 or
                getattr(path.lstat(),"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("guard file")
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                raise ValueError("guard revision")


class Device:
    def __init__(self, core, folder, npu):
        graph = core.read_model(str(folder / "model.onnx"))
        self.size = 128 if npu else 512
        self.fixed = npu
        options = {"PERFORMANCE_HINT":"LATENCY"}
        if npu:
            graph.reshape({port:[1,self.size] for port in graph.inputs})
            options["NPU_TURBO"] = False
        else:
            options.update(INFERENCE_NUM_THREADS=2, ENABLE_CPU_PINNING=False,
                           INFERENCE_PRECISION_HINT="f32")
        self.model = core.compile_model(graph, "NPU" if npu else "CPU", options)
        if list(self.model.get_property("EXECUTION_DEVICES")) != (["NPU.0"] if npu else ["CPU"]):
            raise ValueError("guard device")
        self.request = self.model.create_infer_request()

    def predict(self, ids):
        import numpy as np
        n = len(ids)
        if not 2 < n <= self.size:
            raise ValueError("guard window")
        size = self.size if self.fixed else n
        tokens = np.ones((1,size), dtype=np.int64)
        tokens[0,:n] = ids
        mask = np.zeros_like(tokens)
        mask[0,:n] = 1
        logits = self.request.infer(dict(input_ids=tokens, attention_mask=mask,
                                         token_type_ids=np.zeros_like(tokens)))[0]
        if logits.shape != (1,size,21) or not np.isfinite(logits).all():
            raise ValueError("guard logits")
        logits = logits[0,:n].astype(np.float32)
        probs = np.exp(logits-logits.max(axis=1,keepdims=True))
        return probs / probs.sum(axis=1,keepdims=True)


class Guard:
    def __init__(self, folder):
        verify(folder)
        import openvino as ov
        from tokenizers import Tokenizer
        self.tok = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tok.no_truncation()
        self.tok.no_padding()
        labels = json.loads((folder / "config.json").read_text(encoding="utf8"))["id2label"]
        self.labels = [labels[str(i)].partition("-")[::2] for i in range(21)]
        if {k for tag,k in self.labels if tag!="O"} != set(KIND):
            raise ValueError("guard labels")
        core = ov.Core()
        self.cpu = Device(core, folder, False)
        self.npu = None
        try:
            npu = Device(core, folder, True)
            self.qualify(npu)
            self.npu = npu
        except Exception:
            # One failed qualification disables acceleration until the next worker.
            self.npu = None

    def qualify(self, other):
        import numpy as np
        for sample in ("联系人孟雪晴，资料发到 qa12@example.invalid。",
                       "家庭地址在桃园巷十一号，明早去北楼上课。",
                       "登记的生日是2000年5月7日，记得周三交回执。"):
            ids = self.tok.encode(sample).ids
            a,b = self.cpu.predict(ids),other.predict(ids)
            order = np.sort(a, axis=1)
            if (a.shape != b.shape or not np.isfinite(b).all() or
                    np.any((a.argmax(-1)!=b.argmax(-1)) & (order[:,-1]-order[:,-2]>=.2))):
                raise ValueError("guard device disagreement")

    def window(self, ids):
        if self.npu is not None and 16 <= len(ids) <= self.npu.size:
            try:
                return self.npu.predict(ids), "npu"
            except Exception:
                self.npu = None
        return self.cpu.predict(ids), "cpu"

    def detect(self, text):
        import numpy as np
        enc = self.tok.encode(text, add_special_tokens=False)
        ids,offsets = enc.ids,enc.offsets
        n = len(ids)
        if not n or len(offsets)!=n:
            raise ValueError("guard tokens")
        scores = np.empty((n,21), np.float32)
        margins = np.full(n,-1,np.int32)
        # Reserve the two special tokens. At overlaps use the window with more context.
        for start in range(0,n,510-128):
            end = min(n,start+510)
            p,device = self.window([0]+ids[start:end]+[2])
            p = p[1:-1]
            if p.shape != (end-start,21) or not np.isfinite(p).all():
                raise ValueError("guard prediction")
            d = np.arange(end-start)
            margin = np.minimum(d,end-start-1-d)
            take = margin>margins[start:end]
            scores[start:end][take] = p[take]
            margins[start:end][take] = margin[take]
            if end==n:
                break
        if (margins<0).any():
            raise ValueError("guard incomplete")
        # All overlapping windows, including the tail, exceed the NPU input size.
        return dict(spans=self.decode(text,offsets,scores), ready=self.npu is not None,
                    device=device if n<=510 else "cpu")

    def decode(self, text, offsets, scores):
        spans = []
        current = None
        for j,p,(a,b) in zip(scores.argmax(-1),scores.max(-1),offsets,strict=True):
            if a==b:
                continue
            if not 0<=a<b<=len(text):
                raise ValueError("guard offset")
            tag,kind = self.labels[j]
            if tag=="O":
                current = None
            elif tag=="B" or current is None or current[2]!=kind:
                current = [a,b,kind,float(p)]
                spans.append(current)
            else:
                current[1] = max(b,current[1])
                current[3] = min(float(p),current[3])
        if len(spans)>128:
            raise ValueError("guard count")
        return [(a,b,KIND[k],p) for a,b,k,p in spans]
