"""Read-only Alpha discovery. --apply can stage the verified installer, never run it."""
import argparse
import ctypes
import hashlib
import http.client
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request


VERSION = "0.5.0"
ASSET = f"Alpha-{VERSION}-x64-Installer.exe"
URL = f"https://github.com/Alpha-zua/alpha-releases/releases/download/v{VERSION}/{ASSET}"
# GitHub release assets, https://github.com/Alpha-zua/alpha-releases/releases/expanded_assets/v0.5.0
SHA256 = "6e49a7038a0aa3cd42f3d04c4f96172908f5e697ef6f746df5b86081b0ef1886"
MAX_BYTES = 300 * 1024 * 1024
DEFAULT = r"D:\Alpha\Alpha.exe"


class Stop(Exception):
    def __init__(self, step, message, code=3):
        self.step, self.message, self.code = step, message, code


def need(value, step, message, code=4):
    if not value:
        raise Stop(step, message, code)


def windows_path(text, *, exe=False):
    value = str(text)
    p = PureWindowsPath(value)
    need(p.is_absolute() and re.fullmatch("[a-zA-Z]:", p.drive) and len(p.parts) > 1
         and len(value) <= (220 if exe else 100)
         and str(p) == value.replace("/", "\\").rstrip("\\")
         and all(x not in (".", "..") and x == x.strip() and x.isprintable() and not x.endswith(".")
                 and not re.search(r"""[<>:"/\\|?*'%]""", x)
                 and not re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(\..*)?", x)
                 for x in p.parts[1:]) and (not exe or p.name.lower() == "alpha.exe"),
         "paths", "请提供本机固定盘的绝对路径。程序路径必须指向 Alpha.exe。", 2)
    return p


def present(path):
    for item in (*reversed(path.parents), path):
        try:
            st = item.lstat()
        except FileNotFoundError:
            return False
        need(not stat.S_ISLNK(st.st_mode) and not getattr(st, "st_file_attributes", 0) & 1024
             and (stat.S_ISDIR(st.st_mode) or item == path and stat.S_ISREG(st.st_mode) and st.st_nlink == 1),
             "paths", "发现链接、重解析点或异常文件，未执行操作。")
    return True


def fixed(path):
    return ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(path.anchor)) == 3


def paths(root, explicit):
    base = windows_path(root)
    exe = windows_path(explicit, exe=True) if explicit is not None else None
    need(os.name == "nt" and sys.platform == "win32" and sys.maxsize > 2**32
         and sys.version_info >= (3, 12) and sys.flags.isolated and sys.dont_write_bytecode
         and sys.flags.utf8_mode, "platform", "请在 Windows 使用 64 位 Python 3.12+ 和 -I -B -X utf8。", 3)
    need(fixed(base) and (not exe or fixed(exe)), "paths", "需要本机固定磁盘。", 2)
    root = Path(base)
    repo = Path(__file__).resolve().parents[1]
    need(repo != root and repo not in root.parents and root not in repo.parents,
         "paths", "运行目录与仓库不能相互包含。", 2)
    need(not present(root) or root.is_dir(), "paths", "运行目录被其他文件占用。")
    return root, Path(exe) if exe else None


def ps(script, **extra):
    """Capture only local discovery metadata. Do not relay subprocess output."""
    buf = ctypes.create_unicode_buffer(32768)
    need(0 < ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf)) < len(buf),
         "platform", "找不到 Windows 系统目录。")
    system = Path(buf.value)
    engine = system / "WindowsPowerShell/v1.0/powershell.exe"
    header = "$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);\n"
    result = subprocess.run([str(engine), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", header + script],
                            cwd=system, env=dict(os.environ, PSModulePath=str(engine.parent / "Modules"), **extra),
                            stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            creationflags=subprocess.CREATE_NO_WINDOW, timeout=40)
    need(result.returncode == 0, "inventory", "无法核对进程、端口或版本。请检查本机 PowerShell 权限。")
    return json.loads(result.stdout.decode("utf-8-sig"))


INVENTORY = r"""
$procs=@(Get-Process -Name Alpha -ErrorAction SilentlyContinue)
$ports=@(Get-NetTCPConnection -State Listen | Where-Object {$_.LocalPort -eq 5031})
$paths=@($procs | ForEach-Object {[string]$_.Path} | Sort-Object -Unique)
$owner=''
if ($ports.Count -eq 1 -and $ports[0].LocalAddress -eq '127.0.0.1') {
    $owner=[string]($procs | Where-Object {$_.Id -eq $ports[0].OwningProcess}).Path
}
@{running=$paths; listening=($ports.Count -gt 0); owner=$owner} | ConvertTo-Json -Compress
"""
VERSION_INFO = r"""
$file=Get-Item -LiteralPath $env:CHECK_ALPHA_PATH -Force
@{name=$file.VersionInfo.ProductName; version=$file.VersionInfo.FileVersion} | ConvertTo-Json -Compress
"""


def installed_paths(root):
    import winreg
    candidates = [DEFAULT, root / "Alpha/Alpha.exe", root / "tools/alpha/Alpha.exe"]
    for key, suffix in (("LOCALAPPDATA", "Programs/Alpha/Alpha.exe"), ("ProgramFiles", "Alpha/Alpha.exe")):
        if os.environ.get(key):
            candidates.append(Path(os.environ[key]) / suffix)
    key = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, key) as parent:
                for i in range(winreg.QueryInfoKey(parent)[0]):
                    try:
                        with winreg.OpenKey(parent, winreg.EnumKey(parent, i)) as item:
                            name = str(winreg.QueryValueEx(item, "DisplayName")[0])
                            if not re.fullmatch(r"Alpha(?: \d+\.\d+\.\d+)?", name, re.I):
                                continue
                            for field in ("InstallLocation", "DisplayIcon"):
                                try:
                                    raw = winreg.QueryValueEx(item, field)[0]
                                except OSError:
                                    continue
                                if type(raw) is str and raw.strip():
                                    raw = re.sub(r",\s*-?\d+$", "", raw).strip('"')
                                    candidates.append(Path(raw) / "Alpha.exe" if field == "InstallLocation" else raw)
                    except OSError:
                        continue
        except OSError:
            continue
    for item in candidates:
        try:
            path = Path(windows_path(item, exe=True))
        except Stop:
            continue
        if fixed(path) and present(path):
            yield path


def compatible(exe):
    need(present(exe) and exe.is_file(), "alpha_exe", "未找到指定的 Alpha.exe，请核对安装位置。", 3)
    archive = exe.parent / "resources/app.asar"
    need(present(archive) and archive.is_file() and archive.stat().st_size > 0,
         "client", "已发现程序，但安装结构与支持的 Alpha 版本不符。请核对来源。")
    meta = ps(VERSION_INFO, CHECK_ALPHA_PATH=str(exe))
    need(meta.get("name") == "Alpha" and meta.get("version") in (VERSION, VERSION + ".0"),
         "version", "当前程序与经过核对的 Alpha 0.5.0 不符。原安装保持不变，不自动降级。")


def discover(root, explicit, checks):
    state = ps(INVENTORY)
    need(type(state.get("running")) is list and type(state.get("listening")) is bool,
         "inventory", "Windows 返回的程序状态异常。")
    running = set()
    for raw in state["running"]:
        need(raw, "process", "无法核实正在运行的 Alpha 的实际路径。")
        item = Path(windows_path(raw, exe=True))
        need(fixed(item), "paths", "运行中的程序不在本机固定盘。")
        running.add(item)
    if state["listening"]:
        need(state.get("owner") and len(running) == 1 and Path(state["owner"]) in running,
             "listener", "5031 端口不属于唯一的本机 Alpha 实例，或存在非回环监听。请本人核查。")
    need(len(running) <= 1, "process", "发现多处运行中的 Alpha，未选择或关闭任何实例。")
    if explicit:
        need(not running or explicit in running, "process", "指定的 Alpha.exe 与当前运行的程序不同。")
        exe = explicit
    elif running:
        exe = next(iter(running))
    else:
        choices = set(installed_paths(root))
        need(len(choices) <= 1, "selection", "发现多个安装位置，请用 --alpha-exe 明确指定可信版本。", 3)
        if not choices:
            return None
        exe = next(iter(choices))
    checks["installed"] = present(exe) and exe.is_file()
    compatible(exe)
    checks.update(compatible=True, running=bool(running), listener=state["listening"])
    need(running, "start", "检测到兼容安装。请本人打开该版本，完成登录和本机授权。", 3)
    need(state["listening"], "api", "请本人在 Alpha 的设置 → 接口与集成启用本机 HTTP API 和主动推送，使用 5031 端口。", 3)
    return exe


def ready_exe(root, explicit=None):
    """Controller API. Pass this Path privately to windows_setup.py --alpha-exe."""
    base, selected = paths(root, explicit)
    exe = discover(base, selected, {})
    need(exe, "install", "请先准备并安装 Alpha 0.5.0。", 3)
    return exe


def verify(path):
    need(present(path) and path.is_file() and 0 < path.stat().st_size <= MAX_BYTES,
         "installer", "安装包大小或类型异常。保留文件，停止安装。")
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    need(actual == SHA256, "installer", "安装包与固定的官方 SHA-256 不符。请勿运行，原文件未覆盖。")


class TrustedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urllib.parse.urlsplit(newurl)
        need(url.scheme == "https" and url.netloc.lower() in {
                 "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"},
             "download", "下载重定向离开可信发布地址，已停止。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def stream_package(out):
    opener = urllib.request.build_opener(TrustedRedirect)
    with opener.open(URL, timeout=90) as response:
        need(response.status == 200, "download", "安装包下载未完成，请核对官方发布页。", 3)
        while chunk := response.read(1024 * 1024):
            need(out.tell() + len(chunk) <= MAX_BYTES, "installer", "安装包超出预期大小。")
            out.write(chunk)


def mark_internet(path):
    # Preserve Windows' Internet zone checks when the owner opens the file.
    with open(str(path) + ":Zone.Identifier", "xb") as zone:
        zone.write(b"[ZoneTransfer]\r\nZoneId=3\r\n")


def stage(dest):
    need(not present(dest), "installer", "目标已存在，不覆盖。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    need(present(dest.parent) and dest.parent.is_dir(), "paths", "准备目录异常。")
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".alpha-") as tmp:
        part = Path(tmp) / "setup.part"
        try:
            with part.open("xb") as stream:
                stream_package(stream)
        except (OSError, http.client.HTTPException):
            raise Stop("download", "下载未完成。请检查网络或按文档使用官方安装包。") from None
        verify(part)
        mark_internet(part)
        need(not present(dest), "installer", "目标在下载过程中出现，未覆盖。")
        part.rename(dest)  # Windows refuses to replace an existing file.
    verify(dest)


def prepare(root, explicit, apply, checks):
    if discover(root, explicit, checks):
        return
    dest = root / "tools/alpha" / ASSET
    if present(dest):
        verify(dest)
    else:
        need(apply, "prepare", "未检测到 Alpha。可加 --apply 准备官方安装包，或用 --alpha-exe 指向已有程序。", 3)
        stage(dest)
    checks["installer_verified"] = True
    raise Stop("install", f"已核验安装包。请本人在运行根目录下打开 tools\\alpha\\{ASSET}，完成安装和登录后复查。")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Stop("arguments", "仅接受 --root、--alpha-exe、--apply 和 --json。请勿传入凭据。", 2)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", required=True)
    parser.add_argument("--alpha-exe")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json", action="store_true")
    checks = dict(installed=False, compatible=False, running=False, listener=False, installer_verified=False)
    try:
        opts = parser.parse_args(args)
        base, selected = paths(opts.root, opts.alpha_exe)
        prepare(base, selected, opts.apply, checks)
        result = Stop("ready", "Alpha 0.5.0 与本机监听进程匹配。登录、令牌、主动推送仍由本人和桥接程序核实。", 0)
    except Stop as exc:
        result = exc
    except KeyboardInterrupt:
        result = Stop("interrupted", "准备已中断，请先只读复查。")
    except Exception:
        result = Stop("failed", "检查或准备失败，请核查固定盘、文件权限、系统环境与网络。", 4)
    out = dict(status={0: "ready", 2: "invalid", 3: "pending", 4: "blocked"}[result.code],
               step=result.step, message=result.message, checks=checks)
    print(json.dumps(out, ensure_ascii=False) if "--json" in args else f"[{result.step}] {result.message}")
    return result.code


if __name__ == "__main__":
    sys.exit(main())
