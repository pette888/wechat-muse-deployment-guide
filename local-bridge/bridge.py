"""Windows 本地模拟文件桥。仅处理同目录的测试文件，不依赖网络或凭据。"""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

ROOT = Path(r"D:\MuseBridge\temp\Muse-Alpha-Mock")
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
FIXTURES = (
    ("class", "模拟课程群", "周三 15:30 在模拟楼 302 开会，请带蓝色笔记本。"),
    ("class", "模拟课程群", "模拟作业在周五 18:00 前提交。"),
    ("club", "模拟社团", "周六在模拟公园集合。"),
)


def plain(path):
    info = path.lstat()
    return not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or stat.S_ISLNK(info.st_mode))


def read_small(path):
    if not plain(path) or not path.is_file():
        raise ValueError("file")
    with path.open("rb") as src:
        raw = src.read(4097)
    if len(raw) > 4096:
        raise ValueError("size")
    return raw.decode("utf-8-sig").strip()


def publish(path, data):
    # 在同一目录中写完再发布。Windows 上 rename 不会覆盖已有结果。
    tmp = path.with_name("." + secrets.token_hex(12) + ".tmp")
    try:
        with tmp.open("x", encoding="utf-8") as dst:
            json.dump(data, dst, ensure_ascii=False, indent=2)
        if os.name == "nt":
            tmp.rename(path)
        else:
            os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def reply(req, rid):
    if not isinstance(req, dict) or req.get("id") != rid:
        raise ValueError("id")
    op = req.get("type")
    fields = {"ping": {"note"}, "sessions": set(), "search": {"keyword"},
              "messages": {"talker"}}
    if not isinstance(op, str) or op not in fields or set(req) - {"id", "type"} - fields[op]:
        raise ValueError("unsupported")
    if op == "ping":
        return {"pong": True}
    if op == "sessions":
        return {"sessions": [{"talker": room, "name": name}
                             for room, name in dict.fromkeys((r, n) for r, n, _ in FIXTURES)]}
    key = req.get("talker" if op == "messages" else "keyword")
    if not isinstance(key, str) or not 1 <= len(key.strip()) <= 64:
        raise ValueError("query")
    items = [{"talker": r, "name": n, "text": text} for r, n, text in FIXTURES
             if (r == key if op == "messages" else key.strip() in text)]
    return {"count": len(items), "items": items}


def tick(root):
    if not plain(root) or not root.is_dir():
        raise ValueError("invalid folder")
    for marker in root.glob("request-*.ready"):
        rid = marker.name[8:-6]
        if not ID.fullmatch(rid):
            continue
        source = root / f"request-{rid}.json"
        out = root / f"result-{rid}.json"
        ack = root / f"ack-{rid}.txt"
        receipt = root / f"verified-{rid}.json"
        try:
            if not plain(marker) or not marker.is_file():
                continue
            if not os.path.lexists(out):
                if not source.exists():
                    continue
                obj = {"id": rid, "mode": "mock"}
                try:
                    data = reply(json.loads(read_small(source)), rid)
                    obj.update(ok=True, data=data, check=secrets.token_hex(5))
                except (ValueError, RecursionError):
                    obj.update(ok=False, error="invalid_request")
                publish(out, obj)
            if ack.exists() and not os.path.lexists(receipt):
                obj = json.loads(read_small(out))
                if (isinstance(obj, dict) and obj.get("ok") is True and obj.get("id") == rid
                        and obj.get("mode") == "mock" and isinstance(obj.get("check"), str)
                        and re.fullmatch("[a-f0-9]{10}", obj["check"])
                        and read_small(ack) == obj["check"]):
                    publish(receipt, {"id": rid, "mode": "mock", "matched": True})
        except (OSError, ValueError, RecursionError):
            # 文件正被占用或回执尚未写完时，下轮再检查。
            continue


def main():
    parser = argparse.ArgumentParser(description="只处理虚构数据的 Muse 文件桥")
    parser.add_argument("--minutes", type=int, default=60, choices=range(1, 241), metavar="1-240")
    args = parser.parse_args()
    ROOT.mkdir(parents=True, exist_ok=True)
    print(f"MOCK | {ROOT} | {args.minutes} min | Ctrl+C to stop", flush=True)
    deadline = time.monotonic() + 60 * args.minutes
    while time.monotonic() < deadline and not (ROOT / "stop.mock").exists():
        tick(ROOT)
        time.sleep(1)


if __name__ == "__main__":
    main()
