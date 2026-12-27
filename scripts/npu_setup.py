"""Check or prepare the private Intel NPU runtime. No bridge credentials are needed."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request

HERE = Path(__file__).resolve().parent
BRIDGE = HERE.parent / "local-bridge/v14_npu.py"
GUARD_MODULE = BRIDGE.with_name("v14_guard.py")
WORKER = HERE / "npu_export.py"
LOCK = HERE / "npu-lock.json"
LOCK_SHA = "7daf2daf2f795827810b98e4e920e19841d0f4022d8516ac93e16c716c880d02"
DEST = Path("outputs/data/muse-pii-qwen-08b")
PY = Path("python/cpython-3.12-windows-x86_64-none")
SITE = Path("env/Lib/site-packages")
BLOCK = 16 * 1024 ** 2
SAMPLE = "明天正常开会。"
TEST_CODE = "246810"
PROBES = (SAMPLE, "验证码是" + TEST_CODE + "。", SAMPLE)
GUARD_PROBE = "请把资料发到 qa12@example.invalid。"


class Stop(Exception):
    def __init__(self, step, message, code=4):
        self.step, self.message, self.code = step, message, code


def need(ok, step, message, code=4):
    if not ok:
        raise Stop(step, message, code)


def windows_path(value):
    path = PureWindowsPath(value)
    need(path.is_absolute() and re.fullmatch("[A-Za-z]:", path.drive)
         and str(path) == value.replace("/", "\\").rstrip("\\")
         and 1 < len(path.parts) and len(value) <= 100
         and all(p not in (".", "..") and p == p.strip() and not p.endswith(".")
                 and p.isprintable() and not re.search(r"""[<>:"/\\|?*'%]""", p)
                 and not re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(\..*)?", p)
                 for p in path.parts[1:]), "paths", "请提供本地盘符开头的专用绝对目录。", 2)
    return path


def present(path):
    """Reject reparse points, including dangling ones. Do not resolve unknown links."""
    for p in (*reversed(path.parents), path):
        try:
            info = p.lstat()
        except FileNotFoundError:
            return False
        need(not stat.S_ISLNK(info.st_mode)
             and not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
             and (stat.S_ISDIR(info.st_mode) or (p == path and stat.S_ISREG(info.st_mode))),
             "paths", "路径包含异常文件、链接或重解析点。")
    return True


def read_lock():
    data = LOCK.read_text(encoding="utf8").encode()
    need(hashlib.sha256(data).hexdigest() == LOCK_SHA, "lock", "依赖锁文件与安装脚本版本不匹配。")
    return json.loads(data)


def verify(path, record, step):
    need(present(path) and path.is_file() and path.stat().st_size == record["size"],
         step, "文件缺失或大小不符，已停止。")
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    need(actual == record["sha256"], step, "SHA-256 校验失败，已停止。")


def python_dir(root):
    # A prior uv installation may use exactly this local minor-version junction.
    alias = root / PY
    need(present(alias.parent) and alias.parent.is_dir(), "python", "缺少解释器目录。")
    if os.name == "nt" and alias.is_junction():
        target = alias.with_name("cpython-3.12.14-windows-x86_64-none")
        need(present(target) and alias.resolve(strict=True) == target,
             "paths", "解释器链接未指向预期的同级版本。")
        return target
    need(present(alias) and alias.is_dir(), "python", "缺少专用解释器。")
    return alias


def verify_python(root, lock):
    folder = python_dir(root)
    for name, record in lock["python"]["files"].items():
        verify(folder / name, record, "python")


def verify_base(root, lock):
    verify_python(root, lock)
    for item in lock["wheels"]:
        folder = item["package"].replace("-", "_") + "-" + item["version"] + ".dist-info"
        meta = root / SITE / folder / "METADATA"
        need(present(meta) and meta.is_file(), "wheels", "专用推理库版本不完整。")
    for folder in ("onw-inspect", "pii"):
        for name, record in lock[folder]["files"].items():
            verify(root / folder / name, record, folder)
    for name, record in lock["onw-safety4"].items():
        verify(root / "onw-safety4" / name, record, "graphs")
    for sub in ("tmp", "onw-home", "cache", "hf", "compiled-onw-safety4"):
        path = root / sub
        need(not present(path) or path.is_dir(), "paths", "模型缓存路径异常。")


def guard_dir(root, lock):
    return root / "guard-model" / lock["guard"]["revision"][:12]


def verify_guard(folder, lock):
    need(present(folder) and folder.is_dir(), "guard", "缺少 Guard，可用 --apply 补齐。", 3)
    for name, record in lock["guard"]["files"].items():
        verify(folder / name, record, "guard")
        need((folder / name).stat().st_nlink == 1, "guard", "Guard 文件不允许使用硬链接。")


def verify_install(root, lock):
    verify_base(root, lock)
    verify_guard(guard_dir(root, lock), lock)


def prepare_guard(root, lock, apply):
    folder = guard_dir(root, lock)
    if not apply or present(folder):
        verify_guard(folder, lock)
        return
    group = lock["guard"]
    base = f"https://huggingface.co/{group['repository']}/resolve/{group['revision']}/"
    folder.parent.mkdir(exist_ok=True)
    need(present(folder.parent) and folder.parent.is_dir(), "paths", "Guard 目录异常。")
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix=".guard-") as scratch:
        staged = Path(scratch) / "verified"
        staged.mkdir()
        for name, record in group["files"].items():
            remote = name if name == "config.json" else "fp32/" + name
            download(base + remote, record, staged / name)
        verify_guard(staged, lock)
        need(not present(folder), "conflict", "Guard 目标已存在，未覆盖。")
        staged.rename(folder)


class SecureRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        need(urllib.parse.urlsplit(newurl).scheme == "https", "download", "拒绝非 HTTPS 跳转。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url, record, dest):
    """Each retry overwrites only the failed range in our new staging file."""
    need(urllib.parse.urlsplit(url).scheme == "https", "download", "下载地址必须使用 HTTPS。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    size = record["size"]
    opener = urllib.request.build_opener(SecureRedirect)
    with dest.open("xb") as out:
        pos = 0
        while pos < size:
            end = min(pos + BLOCK, size) - 1
            for attempt in range(4):
                out.seek(pos)
                out.truncate()
                request = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
                if size > BLOCK and dest.suffix == ".safetensors":
                    request.add_header("Range", f"bytes={pos}-{end}")
                try:
                    with opener.open(request, timeout=90) as result:
                        if result.status == 206:
                            if result.headers.get("Content-Range") != f"bytes {pos}-{end}/{size}":
                                raise OSError("range")
                            count = end + 1 - pos
                        elif result.status == 200 and pos == 0:
                            count = size
                        else:
                            raise OSError("status")
                        remaining = count
                        while remaining:
                            data = result.read(min(1024 ** 2, remaining))
                            if not data:
                                raise OSError("short")
                            out.write(data)
                            remaining -= len(data)
                        if result.read(1):
                            raise OSError("long")
                    pos += count
                    break
                except (OSError, http.client.HTTPException):
                    if attempt == 3:
                        raise Stop("download", "下载失败或内容不完整，请检查公开下载源与网络。", 3) from None
                    time.sleep(2 ** attempt)
    verify(dest, record, "download")


def fetch_repo(root, lock, folder):
    group = lock[folder]
    base = f"https://huggingface.co/{group['repository']}/resolve/{group['revision']}/"

    def fetch(name):
        download(base + name, group["files"][name], root / folder / name)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(fetch, group["files"]))


def unpack_python(archive, folder):
    # Use the CPython tar filter and also restrict entries to the release's python/ tree.
    temp = folder.parent / "unpack"
    temp.mkdir()
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            name = PureWindowsPath(member.name)
            need((member.isdir() or member.isfile()) and name.parts and name.parts[0] == "python"
                 and ".." not in name.parts and ":" not in member.name,
                 "python", "解释器发行包包含异常路径。")
            tar.extract(member, temp, filter="data")
    (temp / "python").rename(folder)


def environment(root):
    spec = importlib.util.spec_from_file_location("v14_npu", BRIDGE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ROOT = root
    env = module.environment()
    env.update(PIP_CONFIG_FILE=os.devnull, ONW_DENSE_PER="8")
    return env


def run(root, args, step, timeout, data=b""):
    try:
        result = subprocess.run([root / PY / "python.exe", "-I", "-B", "-X", "utf8", *args],
                                input=data, cwd=root, env=environment(root), timeout=timeout,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise Stop(step, "本地准备或推理超时，请检查设备与驱动。") from None
    if step == "device" and result.returncode == 3:
        raise Stop(step, "OpenVINO 未找到 Intel NPU，请先检查设备和驱动。", 3)
    need(result.returncode == 0, step, "本地子进程失败，请按文档检查该步骤。")
    return result.stdout


def bootstrap(root, temp, lock):
    archive = temp / "python.tar.gz"
    download(lock["python"]["url"], lock["python"], archive)
    (root / PY).parent.mkdir()
    unpack_python(archive, root / PY)
    verify_python(root, lock)
    wheels = temp / "wheels"

    def fetch(item):
        download(item["url"], item, wheels / item["url"].rsplit("/", 1)[1])

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(fetch, lock["wheels"]))
    requirements = temp / "requirements.txt"
    requirements.write_text("".join(
        f"{w['package']}=={w['version']} --hash=sha256:{w['sha256']}\n"
        for w in lock["wheels"]), encoding="ascii")
    run(root, ["-m", "pip", "--isolated", "--disable-pip-version-check", "--no-input",
               "--no-cache-dir", "install", "--no-index", "--find-links", wheels, "--no-compile",
               "--only-binary=:all:", "--require-hashes", "--ignore-installed", "--target",
               root / SITE, "-r", requirements], "wheels", 600)


def worker(root, step, data=b"", timeout=600):
    return run(root, ["-S", WORKER, step, BRIDGE], step, timeout, data)


def smoke(root):
    packet = "".join(json.dumps([text, GUARD_PROBE], ensure_ascii=False) + "\n" for text in PROBES)
    lines = worker(root, "smoke", packet.encode("utf8")).splitlines()
    need(len(lines) == len(PROBES), "smoke", "推理进程未完整回复。")
    for expected, raw in zip(PROBES, lines):
        try:
            answer = json.loads(raw)
        except (ValueError, RecursionError):
            raise Stop("smoke", "推理进程回复无效。") from None
        need(isinstance(answer, dict) and answer.get("device") == "NPU.0" and "failure" not in answer,
             "smoke", "没有获得 NPU.0 的有效推理结果。")
        want = SAMPLE if expected == SAMPLE else "验证码是[secret_1]。"
        need(answer.get("chunks") == [[len(expected), want]], "smoke", "模拟文本保留或脱敏检查失败。")
        extra = answer.get("guard")
        start = GUARD_PROBE.index("qa12")
        end = GUARD_PROBE.index("。")
        need(type(extra) is dict and extra.get("device") in ("cpu","npu")
             and type(extra.get("ready")) is bool and (extra["device"]=="cpu" or extra["ready"])
             and type(extra.get("spans")) is list
             and any(type(row) is list and len(row)==4 and row[:3]==[start,end,"private_email"]
                     and type(row[3]) is float and .8<=row[3]<=1 for row in extra["spans"]),
             "smoke", "Guard 未能在虚构测试中准确定位邮箱。")


def install(target, lock, checks):
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    need(present(parent) and parent.is_dir(), "paths", "无法建立模型父目录。")
    need(shutil.disk_usage(parent).free >= 6 * 1024 ** 3, "space", "请预留至少 6 GiB 可用空间。", 3)
    flag = parent / ".muse-pii-qwen-08b.installing"
    try:
        fd = os.open(flag, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_TEMPORARY", 0))
    except FileExistsError:
        raise Stop("busy", "另一次安装尚未完成，请稍后重试。", 3) from None
    try:
        need(not present(target), "conflict", "目标已存在，请重新只读检查。")
        with tempfile.TemporaryDirectory(dir=parent, prefix=".npu-") as scratch:
            temp = Path(scratch)
            root = temp / "runtime"
            for folder in ("tmp", "cache", "hf", "onw-home", "compiled-onw-safety4"):
                (root / folder).mkdir(parents=True)
            bootstrap(root, temp, lock)
            fetch_repo(root, lock, "onw-inspect")
            worker(root, "device", timeout=90)
            checks["device"] = True
            fetch_repo(root, lock, "pii")
            worker(root, "export", timeout=1200)
            prepare_guard(root, lock, True)
            verify_install(root, lock)
            smoke(root)
            need(not present(target), "conflict", "目标已存在，未覆盖。")
            root.rename(target)  # Windows rename fails if the destination appeared concurrently.
            checks.update(assets=True, inference=True)
    finally:
        os.close(fd)
        if not hasattr(os, "O_TEMPORARY"):  # Non-Windows simulation tests only.
            flag.unlink()


def prepare(target, apply, checks):
    lock = read_lock()
    need(WORKER.is_file() and BRIDGE.is_file() and GUARD_MODULE.is_file(),
         "source", "请使用完整仓库，缺少千问或 Guard 推理脚本。", 3)
    if present(target):
        need(target.is_dir(), "conflict", "目标路径不是目录。")
        verify_base(target, lock)
        prepare_guard(target, lock, apply)
        checks.update(assets=True, reused=True)
        if apply:
            worker(target, "device", timeout=90)
            checks["device"] = True
            smoke(target)
            checks["inference"] = True
    elif apply:
        install(target, lock, checks)
    else:
        raise Stop("missing", "模型环境尚未准备，使用 --apply 执行安装。", 3)


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        raise Stop("arguments", "只接受 --root、--apply 和 --json，请参阅 --help。", 2)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = Arguments(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json", action="store_true")
    checks = dict(assets=False, device=False, inference=False, reused=False)
    try:
        args = parser.parse_args(argv)
        root = windows_path(args.root)
        need(os.name == "nt" and sys.version_info >= (3, 12) and sys.maxsize > 2 ** 32
             and sys.implementation.name == "cpython" and sys.flags.isolated and sys.dont_write_bytecode,
             "platform", "请用 64 位 Windows CPython 3.12+ 和 -I -B -X utf8 运行。", 3)
        need(ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root.anchor)) == 3,
             "paths", "需要本地固定磁盘。", 2)
        base = Path(root)
        present(base)
        need(base.resolve() == base, "paths", "请选择无别名和重定向的本地目录。", 2)
        prepare(base / DEST, args.apply, checks)
        message = "NPU.0 模拟文本验证通过。" if args.apply else "本地文件校验通过，本次未启动推理。"
        code, step = 0, "verified" if args.apply else "checked"
    except Stop as exc:
        code, step, message = exc.code, exc.step, exc.message
    except (Exception, KeyboardInterrupt):
        code, step, message = 4, "setup", "准备中断或本地环境异常，请检查目录权限、空间和依赖。"
    status = {0: "ready", 2: "invalid", 3: "pending", 4: "blocked"}[code]
    if "--json" in argv:
        print(json.dumps(dict(status=status, step=step, message=message, checks=checks), ensure_ascii=False))
    else:
        print(f"[{step}] {message}")
    return code


if __name__ == "__main__":
    sys.exit(main())
