"""Worker for npu_setup.py. Executed in the isolated model interpreter only."""
import importlib.util
import json
from pathlib import Path
import sys


def offline(event, args):
    if event.startswith("socket.") or event in ("os.system", "os.startfile", "subprocess.Popen"):
        raise PermissionError("offline")


def export(root):
    # ONW imports first to disable the optional OpenVINO telemetry module.
    from onw import ir
    from onw.ir import f32c, i64
    from onw.models import qwen3_5_moe as qwen
    import numpy as np
    import openvino as ov
    import openvino.opset13 as ops

    # Reproduce the bridge's S4 export without editing the downloaded ONW code.
    base_weight, base_rms = ir.weight, ir.rmsnorm

    def weight(w, fmt="q4g128"):
        if fmt != "q8g128":
            return base_weight(w, fmt)
        # NPU FP16 arithmetic can flush a subnormal scale to zero.
        rows, cols = w.shape
        groups = np.asarray(w, np.float32).reshape(rows, cols // 128, 128)
        scale = np.maximum(np.abs(groups).max(-1, keepdims=True) / 127.0, 2.0 ** -14)
        codes = np.rint(groups / scale).clip(-127, 127).astype(np.int8)
        decoded = ops.multiply(ops.convert(ops.constant(codes), ov.Type.f16),
                               ops.constant(scale.astype(np.float16)))
        return ops.convert(ops.reshape(decoded, i64([rows, cols]), False), ov.Type.f32)

    def l2norm(x, eps=1e-6):
        scale = ops.maximum(ops.reduce_max(ops.abs(x), i64([-1]), True), f32c(1e-2))
        z = ops.divide(x, scale)
        squares = ops.reduce_sum(ops.multiply(z, z), i64([-1]), True)
        adjustment = ops.divide(f32c(np.sqrt(eps)), scale)
        return ops.divide(z, ops.sqrt(ops.add(squares, ops.multiply(adjustment, adjustment))))

    def rmsnorm(x, gamma, eps, plus_one=False, prescale=1.0, **kwargs):
        if prescale != 1.0:
            x = ops.multiply(x, f32c(1.0 / prescale))
            eps /= prescale ** 2
        return base_rms(x, gamma, eps, plus_one, maxscale=True, boost=2.0)

    ir.weight, ir.l2norm, ir.rmsnorm = weight, l2norm, rmsnorm
    # ONW accepts either spelling of the text prefix. Keep a read-only view over
    # the original safetensors file instead of storing a second set of weights.
    src = root / "pii"
    cfg = qwen.text_config(str(src))
    if cfg["model_type"] != "qwen3_5_text" or cfg["tie_word_embeddings"] is not True:
        raise ValueError("unexpected model type")
    cfg.update(mtp_num_hidden_layers=0, architectures=["Qwen3_5ForCausalLM"], dtype="bfloat16")
    view = root / "tmp" / "text"
    view.mkdir()
    (view / "config.json").write_text(json.dumps(cfg, indent=2), encoding="utf8")
    weights = qwen.Checkpoint(str(src))
    weights.where = {k: v for k, v in weights.where.items() if k.startswith("model.language_model.")}
    if len(weights.where) != 320 or qwen.prefix(weights) != "model.language_model.":
        raise ValueError("unexpected text tensor set")
    qwen.Checkpoint = lambda _: weights
    qwen.export(str(view), str(root / "onw-safety4"), sizes=(1, 4), T=1024,
                fmt="q4g128", dn_fmt="q8g128", attn_fmt="q8", norm_maxscale=True, mtp_fmt=None)


def main():
    if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
        return 2
    action, bridge = sys.argv[1:]
    root = Path.cwd()
    if action == "smoke":
        # Use the production IPC entry point, including its own device, version,
        # interpreter, prompt digest and offline checks. Override only this process.
        spec = importlib.util.spec_from_file_location("v14_npu", bridge)
        worker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(worker)
        worker.ROOT = root
        worker.PYTHON = root / "python/cpython-3.12-windows-x86_64-none/python.exe"
        sys.argv = [bridge, "--filter"]
        return worker.main()

    sys.addaudithook(offline)
    sys.path.append(str(root / "env/Lib/site-packages"))
    sys.path.insert(0, str(root / "onw-inspect"))
    import onw
    if onw.__version__ != "3.21.1":
        return 4
    if action == "device":
        import openvino as ov
        core = ov.Core()
        if not any(name in ("NPU", "NPU.0") for name in core.available_devices):
            return 3
    elif action == "export":
        export(root)
    else:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
