"""Check the pinned fictional corpus offline. --npu explicitly opts in to local inference."""
import argparse
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import time
import unicodedata


REPO = Path(__file__).resolve().parents[1]
CORPUS = REPO / "data/privacy-synthetic.jsonl"
DIGEST = "e668724c7567724ec877df7df07c9a8412ebf6c35bf6a8c711d27edab3c09a6f"
GROUPS = {"base": (36, 24, 54), "A": (56, 37, 137), "B": (64, 46, 206),
          "edge": (20, 18, 37), "C": (39, 66, 75), "extra": (29, 15, 36)}
PYTHON = "python/cpython-3.12-windows-x86_64-none/python.exe"


def require(ok):
    if not ok:
        raise ValueError("failed check")


def norm(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))


def load():
    raw = CORPUS.read_bytes().replace(b"\r\n", b"\n")
    require(hashlib.sha256(raw).hexdigest() == DIGEST)
    rows = [json.loads(line) for line in raw.splitlines()]
    require(len({row["text"] for row in rows}) == len(rows) == 244)
    for n, row in enumerate(rows, 1):
        require(set(row) == {"synthetic", "group", "text", "hide", "keep"})
        require(row["synthetic"] is True and row["group"] in GROUPS and norm(row["text"]))
        for field in ("hide", "keep"):
            labels = row[field]
            require(type(labels) is list and len(set(map(norm, labels))) == len(labels))
            for value in labels:
                marker = field == "keep" and n in (232, 236, 237) and value == "可疑指令已隐藏"
                require(norm(value) and (marker or norm(value) in norm(row["text"])))
    for group, counts in GROUPS.items():
        subset = [row for row in rows if row["group"] == group]
        require((len(subset), sum(len(r["hide"]) for r in subset),
                 sum(len(r["keep"]) for r in subset)) == counts)
    return rows


def score(row, output):
    text = norm(output)
    if not text:
        return 0, 0, 1
    return (sum(norm(k) not in text for k in row["hide"]),
            sum(norm(k) in text for k in row["keep"]), 0)


def self_check():
    case = {"hide": ["１２ ３"], "keep": ["开会"]}
    require(score(case, "１２3 开会") == (0, 1, 0))
    require(score(case, "[secret_1] 开 会") == (1, 1, 0))
    require(score(case, "") == (0, 0, 1))


def measure(rows, privacy, unavailable):
    start = time.perf_counter()
    require(privacy("明天正常开会。") == "明天正常开会。" and privacy.worker.device == "NPU.0")
    cold = round(1000 * (time.perf_counter() - start))
    require(privacy.guard_stats()["guard_online"])
    masked = retained = pending = visible = 0
    latency, failed = [], []
    for n, row in enumerate(rows, 1):
        start = time.perf_counter()
        try:
            output = privacy(row["text"])
        except unavailable:
            output = ""
        latency.append(1000 * (time.perf_counter() - start))
        hit, kept, delayed = score(row, output)
        masked += hit
        retained += kept
        pending += delayed
        if not delayed:
            visible += len(row["hide"]) - hit
        if delayed or hit != len(row["hide"]) or kept != len(row["keep"]):
            failed.append(n)
    stats = privacy.guard_stats()
    require(stats["guard_online"] and not stats["guard_errors"])
    return dict(device="NPU.0", guard=stats, cold_ms=cold, p50_ms=round(statistics.median(latency)),
                p95_ms=round(sorted(latency)[math.ceil(len(latency) * 0.95) - 1]),
                masked=masked, retained=retained, visible=visible, pending=pending,
                failed_rows=failed)


def module(name):
    path = REPO / "local-bridge" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def worker_module(model):
    m = module("v14_npu")
    m.ROOT, m.PYTHON = model, model / PYTHON
    return m


def inference(rows, root):
    require(sys.platform == "win32" and sys.flags.isolated and sys.dont_write_bytecode)
    model = root / "outputs/data/muse-pii-qwen-08b"
    # Readiness check only. Installation and network operations are never requested here.
    proc = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8",
                           REPO / "scripts/npu_setup.py", "--root", root, "--json"],
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=300)
    require(proc.returncode == 0 and (model / PYTHON).is_file())
    worker = worker_module(model)
    # LocalWorker launches its own __file__ in the model directory. Route the child
    # through this wrapper so a custom root is applied in both processes, in memory.
    worker.__file__ = str(Path(__file__).resolve())
    module("v14_guard")
    module("v14_guard_rules")
    module_privacy = module("v14_privacy")
    privacy = module_privacy.Privacy()
    try:
        return measure(rows, privacy, worker.Unavailable)
    finally:
        privacy.close()


def main():
    if sys.argv[1:] == ["--filter"] and sys.flags.no_site:
        model = Path.cwd()
        require(sys.platform == "win32" and sys.flags.isolated and sys.dont_write_bytecode
                and model.name == "muse-pii-qwen-08b"
                and os.path.samefile(model / PYTHON, sys.executable))
        return worker_module(model).main()
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--npu", action="store_true", help="run all cases with an already prepared NPU")
    parser.add_argument("--root", type=Path, help="same absolute Windows root used by npu_setup.py")
    args = parser.parse_args()
    if args.npu != (args.root is not None) or args.root is not None and not args.root.is_absolute():
        parser.error("use --npu and --root ABSOLUTE_PATH together")
    stage = "corpus"
    try:
        rows = load()
        self_check()
        report = dict(synthetic=True, samples=len(rows), sensitive=sum(len(r["hide"]) for r in rows),
                      keep=sum(len(r["keep"]) for r in rows), inference=False)
        if args.npu:
            stage = "npu"
            report.update(inference(rows, args.root), inference=True)
        print(json.dumps(report, ensure_ascii=True))
        return int(bool(report.get("failed_rows")))
    except (Exception, KeyboardInterrupt):
        print(json.dumps(dict(error=stage, complete=False)))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
