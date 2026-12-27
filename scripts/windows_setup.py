"""Provision one independent, user-approved Windows V14 analysis bridge."""
import argparse
import asyncio
import contextlib
import ctypes
from dataclasses import dataclass
import hashlib
import io
import json
import logging
import os
from pathlib import Path, PureWindowsPath
import re
import runpy
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import urllib.request
import uuid
import zipfile

SOURCE = Path(__file__).resolve().parents[1] / "local-bridge"
TEMPLATE = r"D:\MuseBridge"
ALPHA_EXE = r"D:\Alpha\Alpha.exe"
FLAGS = ["-I", "-B", "-X", "utf8"]
SDK_REV = "7765e008f105eab11b27c8b041e99f8701c60d64"
SDK_URL = "https://codeload.github.com/meta/muse-gadget-sdk/zip/" + SDK_REV
# The 48 .py files of the linux/musegadget package, with LF line endings.
SDK_HASH = "3287265e8ebc9e8856eca15c5adf5b403a151efe8ca711aecf75bf0cb457f20a"
WHEELS = ("cryptography==51.0.1", "websockets==17.4", "certifi==2026.11.20",
          "cffi==2.1.1", "pycparser==3.12")
APP_FILES = """
alpha_client.py alpha_mcp.py bridge.py digest.py echo_filter.py extensions.py
history_sync.py live.py media_bridge.py pages.py routing.py release_events.py
release_policy.py release_runtime.py release_source.py release_review.py
v6_direct.py v6_link.py v6_vault.py v6_pair.py v6_pair_hashes.json
v13_connector.py v13_delivery.py v13_feed.py v13_local.py v13_origin.py
v13_pair.py v13_resident.py v13_review.py v13_scheduled.py v13_service.ps1
v13_tools.py v14_guard.py v14_guard_rules.py v14_mailbox.py v14_npu.py v14_reconnect.py v14_pipeline.py v14_privacy.py v14_rollback.py
v14_scope.py v14_review_recovery.py Tray.cs V13.md Muse.txt
""".split()
ROOT_FIELDS = {"alpha_mcp.py": 1, "bridge.py": 1, "live.py": 2, "release_runtime.py": 1,
               "v6_vault.py": 1, "v6_pair.py": 1, "v13_service.ps1": 1, "v14_npu.py": 1,
               "Tray.cs": 2}
TASK = "Muse-Alpha-Review-V13"
STARTUP = "MuseAlphaReadOnlyV3"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RELEASE = "Muse-Alpha-V13-Release"
APP = "app-V14-local"


class Stop(Exception):
    """Only fixed status strings leave the installer."""
    def __init__(self, step, message, code=3):
        self.step, self.message, self.code = step, message, code


def require(ok, step, message, code=4):
    if not ok:
        raise Stop(step, message, code)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def tree_hash(files):
    return digest("\n".join(sorted(f"{name} {digest(data)}" for name, data in files.items())).encode())


def windows_path(value, *, alpha=False):
    path = PureWindowsPath(value)
    require(re.fullmatch("[a-zA-Z]:", path.drive) and path.is_absolute() and len(path.parts) > 1
            and len(value) <= (220 if alpha else 100)
            and str(path) == value.replace("/", "\\").rstrip("\\")
            and all(p not in (".", "..") and p == p.strip() and not p.endswith(".")
                    and p.isprintable() and not re.search(r"""[<>:"/\\|?*'%]""", p)
                    and not re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(\..*)?", p)
                    for p in path.parts[1:])
            and (not alpha or path.name.lower() == "alpha.exe"),
            "paths", "请使用本机盘符开头的短绝对路径，根目录须为专用子目录，Alpha 路径须指向 Alpha.exe。", 2)
    return path


def present(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    require(not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 1024
            and (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
            "paths", "发现链接、重解析点或异常文件，已停止。")
    return True


def safe(path):
    for p in [*reversed(path.parents), path]:
        if not present(p):
            return False
        require(p == path or p.is_dir(), "paths", "上级目录异常。")
    return True


def read(path, limit=4 * 1024 * 1024):
    require(safe(path) and path.is_file() and 0 < path.stat().st_size <= limit, "files", "文件不存在或大小异常。")
    return path.read_bytes()


def create(path, data):
    """Atomic no-clobber on NTFS, including when interrupted during a write."""
    require(not present(path) and safe(path.parent), "files", "目标已存在或目录不安全，不覆盖。")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".install-", delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if os.name == "nt":
        # Unlike POSIX rename, Windows rename fails if the target already exists.
        os.rename(f.name, path)
    else:
        try:
            os.link(f.name, path)
        finally:
            os.unlink(f.name)


@dataclass(frozen=True)
class Layout:
    root: Path
    alpha: Path

    def __post_init__(self):
        data = self.root / "outputs" / "data"
        release = data / RELEASE
        for name, path in dict(
            data=data, release=release, private=release / "private", app=release / APP,
            site=release / "sdk-env/Lib/site-packages", py=release / "sdk-env/Scripts/python.exe",
            home=data / "Muse-Alpha-V3/private", box=self.root / "temp/Muse-Alpha-V3",
            pair=self.root / "tools/muse-ble/pair", model=data / "muse-pii-qwen-08b",
            exe=release / APP / "Liuli.exe", manifest=release / "windows-v14.json",
        ).items():
            object.__setattr__(self, name, path)


def render(name, raw, lay):
    text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    if name in ROOT_FIELDS:
        require(text.count(TEMPLATE) == ROOT_FIELDS[name], "source", "公开版路径模板不匹配。")
    if name == "live.py":
        require(text.count(ALPHA_EXE.lower()) == 1, "source", "Alpha 进程校验模板不匹配。")
    if name == "v6_pair.py":
        require(TEMPLATE + r"\tools\muse-ble" in text, "source", "配对工具路径模板不匹配。")
        # The original, byte-pinned Windows kit used CRLF. A Git checkout
        # using LF must pass the same content check in the pairing process.
        old = "hashlib.sha256(p.read_bytes()).hexdigest()"
        require(text.count(old) == 1, "source", "蓝牙摘要校验模板不匹配。")
        text = text.replace(old, r'hashlib.sha256(p.read_bytes().replace(b"\r\n",b"\n").replace(b"\n",b"\r\n")).hexdigest()')
        prompts = {
            "输完请稍等驱动切换提示。":
                "确认控制器为 Intel 8087:0033，先保持原驱动。点击准备后，请本人在 6 分钟内按指南"
                "手动切到 WinUSB。程序不会切换驱动。未准备好请直接关闭。",
            r"已就绪，正在等待临时驱动。\n有系统授权提示时，请核对来源后确认。请保留此窗口。":
                r"现在请本人按指南将 8087:0033 临时切到 WinUSB，限时 6 分钟。\n"
                "请保留此窗口。结束后恢复原驱动并核验蓝牙，结果不明时不要重复配对。",
        }
        for previous, current in prompts.items():
            require(text.count(previous) == 1, "source", "配对窗口提示模板不匹配。")
            text = text.replace(previous, current)
    text = text.replace(TEMPLATE, str(lay.root))
    if name == "live.py":
        text = text.replace(ALPHA_EXE.lower(), str(lay.alpha).lower())
    if name == "Tray.cs":
        text, hits = re.subn(r"static readonly string Python=Path\.Combine\([^;]+;",
                              lambda _: f'static readonly string Python=@"{lay.py}";', text)
        require(hits == 1, "source", "托盘解释器模板不匹配。")
        text = text.replace("本机 Python 3.14", "本机 SDK 环境")
        original = ALPHA_EXE.replace("\\", "\\\\")
        require(text.count(original) == 1, "source", "托盘 Alpha 路径提示模板不匹配。")
        text = text.replace(original, str(lay.alpha).replace("\\", "\\\\"))
    if name == "V13.md":
        text = text.replace(ALPHA_EXE, str(lay.alpha))
    if name.endswith(".py"):
        compile(text, name, "exec")
    return text.encode("utf-8-sig" if name.endswith(".ps1") else "utf-8")


def sources(lay):
    files = {n: render(n, read(SOURCE / n), lay) for n in APP_FILES}
    marker = dict(schema=1, source=tree_hash(files), sdk=SDK_HASH, wheels=WHEELS)
    return files, json.dumps(marker, sort_keys=True).encode()


def model_files(lay):
    if not safe(lay.model):
        return False
    # Reuse the NPU lock, including the only allowed uv minor-version junction.
    checker = Path(__file__).with_name("npu_setup.py")
    require(safe(checker), "model", "请将 npu_setup.py、依赖锁和本脚本放在同一目录。")
    module = runpy.run_path(str(checker))
    try:
        module["verify_install"](lay.model, module["read_lock"]())
    except module["Stop"] as exc:
        raise Stop("model", "本机模型文件或路径未通过校验，请先运行 NPU 模块检查。", exc.code) from None
    return True


def kit_files(lay):
    manifest = json.loads(read(SOURCE / "v6_pair_hashes.json"))
    if not safe(lay.pair / ".venv/Scripts/python.exe") or not safe(lay.pair / "musegadget"):
        return False
    paths = [lay.pair / "pair_bumble.py", *(lay.pair / "musegadget").glob("*.py")]
    return all(safe(p) for p in paths) and {
        p.relative_to(lay.pair).as_posix(): digest(read(p).replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        for p in paths
    } == manifest


def sdk_sources(blob):
    """Never unpack a third-party archive or execute its build scripts."""
    files = {}
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        for entry in archive.infolist():
            name = entry.filename
            prefix = f"muse-gadget-sdk-{SDK_REV}/linux/"
            if not name.startswith(prefix) or not name.endswith(".py"):
                continue
            name = name[len(prefix):].removeprefix("src/")
            if not name.startswith("musegadget/"):
                continue
            name = name.removeprefix("musegadget/")
            require(re.fullmatch(r"(?:\w+/)*\w+\.py", name) and name not in files
                    and len(files) < 48 and entry.file_size <= 4 * 1024 * 1024,
                    "sdk", "SDK 压缩包条目异常。")
            files[name] = archive.read(entry).replace(b"\r\n", b"\n")
    require(tree_hash(files) == SDK_HASH, "sdk", "SDK 源码摘要不匹配，已停止。")
    return files


def runtime_env():
    return {k: v for k, v in os.environ.items() if not k.upper().startswith(
        ("PYTHON", "PIP_", "MUSEGADGET_", "SSL_", "SSLKEYLOG", "WEBSOCKETS_", "TCL_", "TK_"))}


def command(args, step, *, cwd=None, env=None, timeout=120, allowed=(0,)):
    result = subprocess.run(list(map(str, args)), cwd=cwd, env=env or runtime_env(),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    require(result.returncode in allowed, step, "该步骤未通过。请按部署文档核查依赖、权限和状态后重试。")
    return result.returncode, result.stdout


def sdk_ready(lay):
    module = lay.site / "musegadget"
    if not safe(lay.py) or not safe(lay.py.with_name("pythonw.exe")) or not safe(module):
        return False
    files = {p.relative_to(module).as_posix(): read(p).replace(b"\r\n", b"\n")
             for p in module.rglob("*.py")}
    return tree_hash(files) == SDK_HASH and all(
        safe(lay.site / (s.replace("==", "-") + ".dist-info") / "METADATA") for s in WHEELS)


def prepare_sdk(lay):
    if sdk_ready(lay):
        return
    require(not present(lay.release / "sdk-ok"), "sdk", "已安装的 SDK 发生变化，不自动修复。")
    if not present(lay.release / "sdk-env"):
        command([sys.executable, *FLAGS, "-m", "venv", "--copies", lay.release / "sdk-env"], "sdk")
    require(safe(lay.py) and safe(lay.site), "sdk", "SDK 虚拟环境不完整，请先核查。")
    command([lay.py, *FLAGS, "-m", "pip", "--isolated", "--disable-pip-version-check", "install",
             "--no-input", "--no-cache-dir", "--only-binary=:all:", "--no-deps", *WHEELS],
            "sdk", timeout=600)
    with urllib.request.urlopen(SDK_URL, timeout=90) as response:
        blob = response.read(128 * 1024 * 1024 + 1)
    require(len(blob) <= 128 * 1024 * 1024, "sdk", "SDK 包过大。")
    files = sdk_sources(blob)
    for name, data in files.items():
        p = lay.site / "musegadget" / name
        if safe(p):
            require(read(p) == data, "sdk", "SDK 源码冲突。")
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            create(p, data)
    require(sdk_ready(lay), "sdk", "SDK 安装后校验失败。")


def system_dir():
    buf = ctypes.create_unicode_buffer(32768)
    require(0 < ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf)) < len(buf),
            "platform", "未找到系统目录。")
    return Path(buf.value)


def ps(args, step, lay):
    system = system_dir()
    engine = system / "WindowsPowerShell/v1.0/powershell.exe"
    env = dict(runtime_env(), PSModulePath=str(engine.parent / "Modules"), BRIDGE_APP=str(lay.app),
               BRIDGE_HOME=str(lay.home), BRIDGE_BOX=str(lay.box), BRIDGE_TASK=TASK)
    return command([engine, "-NoLogo", "-NoProfile", "-NonInteractive", *args], step,
                   env=env, cwd=system)[1]


INVENTORY = r"""
$ErrorActionPreference='Stop'
$me=[Security.Principal.WindowsIdentity]::GetCurrent()
$admin=([Security.Principal.WindowsPrincipal]::new($me)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$app=$env:BRIDGE_APP
$exe=Join-Path $app Liuli.exe
$py=Join-Path (Split-Path -Parent $app) 'sdk-env\Scripts\pythonw.exe'
$arg='-I -B -X utf8 "'+(Join-Path $app 'v13_resident.py')+'" --run'
$item=Get-ScheduledTask | Where-Object {$_.TaskPath -eq '\' -and $_.TaskName -eq $env:BRIDGE_TASK}
$task='absent'
if ($item) {
    $task='conflict'
    if ($item.Actions.Count -eq 1 -and $item.Actions[0].Execute -eq $py -and
        $item.Actions[0].Arguments -ceq $arg -and $item.Actions[0].WorkingDirectory -eq $app -and
        $item.Principal.UserId -in @($me.Name,$me.User.Value,$env:USERNAME) -and
        $item.Principal.RunLevel -eq 'Limited' -and $item.Principal.LogonType -eq 'Interactive' -and
        $item.Triggers.Count -eq 1 -and $item.Triggers[0].CimClass.CimClassName -eq 'MSFT_TaskLogonTrigger' -and
        $item.Triggers[0].UserId -in @($me.Name,$me.User.Value,$env:USERNAME) -and $item.Triggers[0].Enabled) {
        $task=$item.State.ToString().ToLowerInvariant()
    }
}
$running=@(Get-Process -Name Liuli -ErrorAction SilentlyContinue)
$tray='absent'
if ($running.Count -gt 0) {
    $tray='conflict'
    if ($running.Count -eq 1 -and $running[0].Path -eq $exe) {$tray='running'}
}
@{admin=$admin; task=$task; tray=$tray; interactive=[Environment]::UserInteractive} | ConvertTo-Json -Compress
"""

FOLDERS = r"""
$ErrorActionPreference='Stop'
$me=[Security.Principal.WindowsIdentity]::GetCurrent().User
$sys=[Security.Principal.SecurityIdentifier]::new('S-1-5-18')
$acl=[Security.AccessControl.DirectorySecurity]::new()
$acl.SetOwner($me)
$acl.SetAccessRuleProtection($true,$false)
foreach ($sid in @($me,$sys)) {
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
        $sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
}
foreach ($dir in @($env:BRIDGE_HOME,$env:BRIDGE_BOX)) {
    if ($create -and !(Test-Path -LiteralPath $dir)) {[void][IO.Directory]::CreateDirectory($dir,$acl)}
    $item=Get-Item -LiteralPath $dir -Force
    if (!$item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {throw 'folder'}
    $rules=$item.GetAccessControl()
    if (!$rules.AreAccessRulesProtected -or $rules.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $me.Value) {throw 'owner'}
    foreach ($ace in $rules.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
        if ($ace.IdentityReference.Value -notin @($me.Value,$sys.Value)) {throw 'permission'}
    }
}
"""


def startup(lay, *, install=False):
    import winreg
    value = f'"{lay.exe}" --tray'
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            current, kind = winreg.QueryValueEx(key, STARTUP)
        require(current == value and kind == winreg.REG_SZ, "startup", "发现其他托盘自启配置，不覆盖。")
        return True
    except FileNotFoundError:
        if not install:
            return False
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        winreg.SetValueEx(key, STARTUP, 0, winreg.REG_SZ, value)
    return startup(lay)


def inventory(lay):
    state = json.loads(ps(["-Command", INVENTORY], "inventory", lay))
    require(state.get("admin") is False and state.get("interactive") is True,
            "desktop", "请在本人登录的普通 Windows 桌面运行，不要以管理员或服务身份运行。", 3)
    require(state.get("task") in ("absent", "ready", "running", "disabled", "queued")
            and state.get("tray") in ("absent", "running"),
            "conflict", "发现其他版本的任务、托盘或不兼容的配置，已保留原状。")
    state["startup"] = startup(lay)
    return state


def guard_state(lay, state):
    require(state["task"] != "disabled" and not safe(lay.private / "disabled"),
            "paused", "当前分析已暂停。仅在本人决定恢复后使用原应用的 resume。", 3)
    if not safe(lay.manifest):
        require(not any(safe(p) for p in (lay.release, lay.home.parent, lay.box))
                and state["task"] == state["tray"] == "absent" and not state["startup"],
                "conflict", "已有其他安装或遗留目录。未接管、迁移或覆盖。")
    elif state["task"] != "absent" or state["tray"] != "absent" or state["startup"]:
        require(all(safe(p) for p in (lay.exe, lay.home / "settings.bin", lay.release / "sdk-ok",
                                     *(lay.private / (s + ".dpapi") for s in ("device", "policy", "personal")))),
                "conflict", "已有运行入口但必要文件缺失。请先核查原安装。")


@contextlib.contextmanager
def installer_lock():
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    handle = kernel.CreateMutexW(None, False, r"Local\MuseBridgeWindowsSetup14")
    error = ctypes.get_last_error()
    require(handle, "lock", "无法创建安装锁。")
    try:
        require(error != 183, "lock", "已有安装窗口，请先完成或退出。", 3)
        yield
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))


def secure(lay, fresh):
    if fresh:
        lay.data.mkdir(parents=True, exist_ok=True)
    code = ("import sys,pathlib;sys.path.insert(0,sys.argv[1]);"
            "from release_runtime import secure_folder;"
            "secure_folder(pathlib.Path(sys.argv[2]),create=sys.argv[3]=='1')")
    command([sys.executable, *FLAGS, "-S", "-c", code, SOURCE, lay.private, int(fresh)],
            "private_acl", cwd=system_dir())


def folders(lay, apply):
    if apply:
        for p in (lay.home.parent, lay.box.parent):
            p.mkdir(parents=True, exist_ok=True)
    for p in (lay.home, lay.box):
        require(safe(p) or apply, "folders", "尚未创建本机资料和交换目录，请继续 --apply。", 3)
    ps(["-Command", "$create=$" + ("true" if apply else "false") + "\n" + FOLDERS], "folders", lay)


def verify_app(lay, files):
    require({p.name for p in lay.app.iterdir()} == {*files, "Liuli.exe", "tray.sha256"}
            and all(read(lay.app / name) == data for name, data in files.items())
            and read(lay.app / "tray.sha256") == digest(read(lay.exe)).encode(),
            "application", "应用文件有差异，未覆盖或启动。")


def build_app(lay, files):
    compiler = system_dir().parent / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    require(compiler.is_file(), "compiler", "需要 Windows .NET Framework 4.x 的 64 位 C# 编译器。", 3)
    # mkdtemp uses mode 0700, which adds an Administrators ACE on Windows.
    # A plain child inherits the already protected owner + SYSTEM ACL.
    stage = lay.release / ("build-" + uuid.uuid4().hex)
    stage.mkdir()
    try:
        for name, data in files.items():
            create(stage / name, data)
        command([compiler, "/nologo", "/target:winexe", "/optimize+", "/codepage:65001",
                 "/out:Liuli.exe", "/r:System.Security.dll", "/r:System.Web.Extensions.dll",
                 "/r:System.Drawing.dll", "/r:System.Windows.Forms.dll", "Tray.cs"],
                "compile", cwd=stage)
        create(stage / "tray.sha256", digest(read(stage / "Liuli.exe")).encode())
        command([stage / "Liuli.exe", "--test"], "tray_test", cwd=stage, timeout=25)
        stage.rename(lay.app)  # Windows refuses an existing destination.
    except BaseException:
        # Only our new build's known outputs. Never delete a pre-existing app.
        with contextlib.suppress(OSError, Stop):
            if safe(stage):
                for name in (*files, "Liuli.exe", "tray.sha256"):
                    if present(stage / name):
                        (stage / name).unlink()
                stage.rmdir()
        raise
    verify_app(lay, files)
    secure(lay, False)


def run_module(lay, action, *, gui=False, allowed=(0,)):
    # Only fixed action names and public paths cross the process boundary.
    code = ("import sys,runpy;sys.path.insert(0,sys.argv[1]);"
            "sys.exit(runpy.run_path(sys.argv[2])['worker'](sys.argv[3]))")
    return command([lay.py if gui else sys.executable, *FLAGS, *([] if gui else ["-S"]),
                    "-c", code, lay.app, Path(__file__).resolve(), action],
                   action, cwd=lay.app, timeout=None if gui else 45, allowed=allowed)[0]


def pair(lay):
    control = lay.private / "pairing"
    if not present(lay.private / "device.dpapi"):
        require(kit_files(lay), "ble", "请先准备并核验独立 BLE 工具和配对虚拟环境。", 3)
        require(not any(safe(control / name) for name in ("ready.flag", "done.flag", "cancel.flag")),
                "ble_attempt", "发现未确认的配对尝试。先核查设备、标记和驱动，不自动重试。")
        args = [lay.pair / ".venv/Scripts/python.exe", *FLAGS, lay.app / "v13_pair.py"]
        for option in ("--check", "--pair"):
            code, _ = command([*args, option], "ble", cwd=lay.app, timeout=None, allowed=(0, 2))
            require(code == 0, "ble", "请检查 BLE 文件、原生驱动、蓝牙型号和配对状态。", 3)
        require(present(lay.private / "device.dpapi"), "pair", "尚未配对。请恢复蓝牙后继续 --apply。", 3)
    if safe(control / "ready.flag") and not present(lay.release / "radio-ok"):
        require(run_module(lay, "radio", allowed=(0, 3)) == 0, "radio",
                "请先在 Windows 恢复并核验原蓝牙驱动，再继续 --apply。", 3)
        create(lay.release / "radio-ok", b"1")


def select_local(parent, title, names):
    import tkinter as tk
    from tkinter import ttk
    dialog = tk.Toplevel(parent)
    dialog.title(title)
    dialog.geometry("760x460")
    dialog.attributes("-topmost", True)
    query = tk.StringVar()
    ttk.Label(dialog, text="仅在此窗口显示，搜索后选中一项，按标识核对重名。").pack(pady=6)
    search = ttk.Entry(dialog, textvariable=query)
    search.pack(fill="x", padx=12)
    box = tk.Listbox(dialog, exportselection=False)
    box.pack(fill="both", expand=True, padx=12, pady=6)
    visible, result = [], []

    def refresh(*_):
        box.delete(0, "end")
        visible.clear()
        for ident, name in names.items():
            label = f"{name}    ({ident})"
            if query.get().casefold() in label.casefold():
                visible.append(ident)
                box.insert("end", label)

    def confirm():
        if box.curselection():
            result.append(visible[box.curselection()[0]])
            dialog.destroy()

    ttk.Button(dialog, text="确认选中项", command=confirm).pack(pady=8)
    query.trace_add("write", refresh)
    refresh()
    search.focus_set()
    dialog.grab_set()
    parent.wait_window(dialog)
    require(result, "owner", "本人已取消。", 3)
    return result[0]


def inbound(client, room):
    from extensions import _rows
    from live import check_owner
    from v13_feed import identifier, revoked, scoped
    from echo_filter import fingerprint
    require(room != client.account and not room.lower().endswith("@chatroom"), "echo", "请选择机器人私聊。", 3)
    check_owner()
    data = client.query("messages", {"talker": room, "limit": 50, "offset": 0})
    scoped(data, client.account, room)
    for row in _rows(data, "messages"):
        scoped(row, client.account, room)
        if (row.get("sender_id") != room or revoked(row)
                or any(row.get(k, room) != room for k in ("senderId", "sender"))
                or any(row.get(k) not in (None, False, 0, "0", "false") for k in
                       ("is_self", "isSelf", "is_send", "isSend", "is_sender", "isSender"))):
            continue
        if row.get("server_id") and str(row["server_id"]) != "0":
            return {"roomHash": fingerprint(room), "rawHash": fingerprint(identifier(row))}
    raise Stop("echo", "请先从已绑定的 ClawBot 收到一条回复。")


def setup_alpha(parent):
    from tkinter import simpledialog, messagebox
    from v13_local import PRIVATE, Alpha, check_account, check_owner, fingerprint, room_list, valid, protect
    path = PRIVATE / "settings.bin"
    check_owner()
    saved = safe(path)
    if saved:
        settings = json.loads(protect(read(path, 65536), True))
        client = Alpha(settings["key"])
        client.account = settings["account"]
    else:
        token = simpledialog.askstring("本机 Alpha 授权", "仅在本机输入 Alpha API Token。", show="*", parent=parent)
        require(token, "alpha", "未提供授权。", 3)
        token = re.sub(r"(?i)^Bearer\s+", "", token.strip())
        client = Alpha(token)
        client.timeout = 8
        check_owner()
        accounts = {r["id"]: r["name"] for r in client.accounts() if valid(r["id"])}
        require(accounts, "alpha", "账号列表为空。", 3)
        client.account = select_local(parent, "选择本人微信账号", accounts)
        history = messagebox.askyesno("独立的本机历史同步",
            "是否将该账号所有会话历史同步到本机？\n这项权限独立于稍后选择的分析范围。不需要可选“否”。",
            parent=parent, default="no")
        settings = dict(account=client.account, key=token, history="yes" if history else "no")
    client.timeout = 8
    require(valid(client.account), "alpha", "账号格式无效。")
    check_account(client)
    folder = PRIVATE / fingerprint(client.account)[:24]
    echo = folder / "liuli-filter.json"
    if not safe(echo):
        choices = {k: v for k, v in room_list(client, "").items() if not k.lower().endswith("@chatroom")}
        require(choices, "echo", "未找到候选私聊。", 3)
        room = select_local(parent, "选择本人已绑定的 ClawBot 私聊", choices)
        require(messagebox.askokcancel("确认回流排除",
                f"确认 {choices[room]} 是你的 ClawBot？\n将核对该会话最近 50 条中的入站记录，"
                "仅保存会话与消息标识的摘要。该会话将从自动分析中排除。", parent=parent, default="cancel"),
                "echo", "未确认回流会话。", 3)
        hashes = inbound(client, room)
        check_account(client)
        if not safe(folder):
            folder.mkdir()
        if not saved:
            create(path, protect(json.dumps(settings).encode()))
        create(echo, json.dumps(hashes).encode())
    else:
        require(saved, "echo", "孤立回流记录，未自动接管。")
    from v13_local import load_source
    real, bot = load_source()
    require(real.account == client.account and json.loads(read(echo))["roomHash"] == bot,
            "echo", "回流绑定复查失败。")


def route_value(sid, record, conf):
    require(type(sid) is str and re.fullmatch("[0-9a-f-]{36}", sid) and sid != record["session"],
            "personal", "需要独立的本人微信旁聊 UUID。", 3)
    try:
        ident = uuid.UUID(sid)
    except ValueError:
        raise Stop("personal", "旁聊 UUID 格式不正确。") from None
    require(ident.version == 4 and str(ident) == sid, "personal", "需要标准 UUID4。", 3)
    return dict(owner=conf["owner"], account=conf["account"], bot=conf["bot"], session=sid)


class AccessExpired(Exception):
    """Only a confirmed 401 from the paired instance lookup can enter rotation."""


async def check_sidechat(record, sid, guard):
    from v6_link import sdk
    from v6_vault import select, API, HOST
    link, api = sdk()
    require(guard(), "personal", "授权已变化。")
    vms, status = await asyncio.to_thread(api.fetch_vms_with_status, record["access"], API)
    if status == 401 and guard() and time.time() - record["saved"] >= 120:
        raise AccessExpired()
    require(status == 200 and guard(), "personal", "无法验证配对实例。", 3)
    vm = select(vms, record["vm"], api.vm_session_id)
    conn = link.LinkSession(noise_host=HOST, vm_id=record["vm"], vm_auth_token=vm["vm_auth_token"],
            device=link.DeviceDescription(record["node"], "Owner setup", "1", {}),
            register_device=False, owner_guard=guard, run_command=lambda *_: {"ok": False, "error": "disabled"})
    stop = asyncio.Event()
    task = asyncio.create_task(conn.run(stop))
    try:
        await conn.wait_transport_ready(timeout=25)
        require(not task.done() and not conn.registered.is_set() and guard(), "personal", "授权无法确认。", 3)
        result = await asyncio.wait_for(conn.open_side_chat(sid), 25)
        require(result.exists is True and result.session_id == sid and not task.done()
                and not conn.registered.is_set() and guard(), "personal", "未找到已绑定的专用会话。", 3)
    finally:
        stop.set()
        await asyncio.wait_for(task, 8)


def refresh_route_identity(record, guard):
    from v6_link import sdk
    from v13_local import ROOT, Sealed, device, exclusive
    from release_runtime import rotate

    _, api = sdk()

    class Once:
        @staticmethod
        def refresh_device_token(*args):
            # During setup, keep rotate()'s durable rotating flag even on an
            # ambiguous timeout or 503. Another --apply must not replay it.
            tokens, status = api.refresh_device_token(*args)
            if status != 200 or not tokens:
                raise ValueError("unconfirmed rotation")
            return tokens, status

    try:
        with exclusive(ROOT):
            store = Sealed(ROOT / "device.dpapi")
            require(guard() and device(store.load()) == record, "identity", "配对或授权已变化。")
            updated = rotate(store, record, Once)
            require(device(store.load()) == updated and all(updated[k] == record[k]
                    for k in ("node", "vm", "session")), "identity", "无法核实原配对身份。")
            return updated
    except Exception:
        raise Stop("identity", "配对凭据轮换未确认，请先核查原设备授权，不要重复配对。", 4) from None


def binding():
    from v13_local import ROOT, Sealed, device, verify, load_source
    record = device(Sealed(ROOT / "device.dpapi").load())
    conf = Sealed(ROOT / "policy.dpapi").load()
    client, bot = load_source()
    verify(conf, record, client, bot)
    return record, conf, client, Sealed(ROOT / "personal.dpapi")


def verify_route(record, conf, store):
    from v13_delivery import Personal
    return Personal(SimpleNamespace(targets=(record["session"],)), store,
                    conf["owner"], conf["account"], conf["bot"])


def route_hint(private, decrypt):
    path = private.parent.parent / "muse-setup-private" / "personal-session.dpapi"
    if not safe(path):
        return None
    try:
        return decrypt(read(path, 65536), True).decode("ascii")
    except Exception:
        raise Stop("personal", "本机收件提示无法解密，请使用创建提示的 Windows 账号。", 4) from None


def setup_route(parent):
    from tkinter import simpledialog, messagebox
    from v13_local import ROOT, check_account, exclusive, protect
    from v13_resident import Scope
    record, conf, client, store = binding()
    check_account(client)
    if not present(store.path):
        scope = Scope(ROOT, conf)
        sid = route_hint(ROOT, protect)
        if sid is None:
            entry = simpledialog.askstring("绑定仅本人可收的微信旁聊",
                  "请在此输入与 Linux 收发桥 MUSE_SESSION_ID 一致的专用旁聊 UUID。\n"
                  "不要填写分析旁聊、主会话或其他人的会话。", parent=parent, show="*")
            sid = (entry or "").strip().lower()
        value = route_value(sid, record, conf)

        def guard():
            try:
                return scope.check() and binding()[:2] == (record, conf) and not present(store.path)
            except Exception:
                return False

        try:
            asyncio.run(check_sidechat(record, value["session"], guard))
        except AccessExpired:
            check_account(client)
            record = refresh_route_identity(record, guard)
            require(guard(), "personal", "授权发生变化。")
            # One verification of the same side chat. No rotation loop.
            asyncio.run(check_sidechat(record, value["session"], guard))
        require(messagebox.askokcancel("确认仅本人接收",
            f"已在当前 Muse 实例找到旁聊\n{sid}\n请确认它与本人微信收发桥配置一致，且只有本人接收。\n"
            "安装器不会向微信发送测试消息。", parent=parent, default="cancel"),
            "personal", "未确认收件人。", 3)
        with exclusive(ROOT):
            check_account(client)
            require(guard(), "personal", "授权发生变化。")
            store.save(value)
            require(store.load() == value, "personal", "旁聊绑定复核失败。")
    verify_route(record, conf, store)


def healthy(pulse, conf, now):
    from release_policy import key
    return (pulse.get("stage") == "online" and 0 <= now - pulse.get("time", 0) < 45
            and pulse.get("grant") == key(conf)
            and all(pulse.get(k) is True for k in ("alpha", "muse", "analysis_only", "scheduled_ready",
                                                   "immediate", "npu_online", "guard_online"))
            and pulse.get("route_unavailable") is False
            and all(pulse.get(k) == 0 for k in ("gaps", "send_unknown"))
            # V14 keeps the count of earlier unanswered batches after a verified handoff.
            and pulse.get("wake_pending", pulse.get("unknown")) == 0
            and pulse.get("privacy_retry", 0) == 0
            and pulse.get("incomplete") is False)


def worker(action):
    """Called in an isolated child. No API calls in 'verify' or 'health'."""
    from v13_local import ROOT, Sealed, clean_environment
    clean_environment()
    logging.disable(logging.CRITICAL)
    try:
        if action == "radio":
            from v6_pair import started, binding as driver
            return 0 if driver() == "bthusb" and started() else 3
        if action == "identity":
            from v13_local import device
            device(Sealed(ROOT / "device.dpapi").load())
        elif action == "sdk_test":
            from v6_link import sdk
            sdk()
        elif action in ("health", "verify"):
            rec, conf, _, store = binding()
            verify_route(rec, conf, store)
            if action == "health" and not healthy(Sealed(ROOT / "health.dpapi").load() or {}, conf, time.time()):
                return 3
        elif action == "alpha_test":
            from live import check_owner
            check_owner()
        elif action in ("alpha", "personal", "activate"):
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            try:
                if action == "alpha":
                    setup_alpha(root)
                elif action == "personal":
                    setup_route(root)
                elif not messagebox.askokcancel("启动微信桥 V14",
                        "即将注册当前用户登录时的审阅任务和托盘自启，并立即运行。\n"
                        "已授权的消息经本机隐私处理后会进入 Muse，敏感信息可能漏判。"
                        "提醒通过已确认的专用旁聊发给本人。是否继续？", parent=root, default="cancel"):
                    return 3
            finally:
                root.destroy()
        else:
            return 4
        return 0
    except Stop as exc:
        return exc.code
    except Exception:
        return 3 if action in ("alpha", "alpha_test", "radio", "personal") else 4


def tray_ok(info, now):
    return (info.get("mode") == "live" and info.get("stream") == "LIVE"
            and 0 <= now - info.get("updated", 0) < 30 and info.get("release") == "14"
            and info.get("reviewSource") == "scheduled" and info.get("delivery") == "event+fallback"
            and info.get("echoFilter") is True and info.get("exportEnabled") is False)


def local_health(lay):
    status = lay.box / "status.json"
    if not safe(status):
        return False
    return tray_ok(json.loads(read(status)), time.time()) and run_module(
        lay, "health", allowed=(0, 3)) == 0


def activate(lay):
    state = inventory(lay)
    guard_state(lay, state)
    if state["task"] in ("running", "queued") and state["startup"] and state["tray"] == "running":
        return False
    require(run_module(lay, "activate", gui=True, allowed=(0, 3)) == 0, "activate",
            "尚未同意注册或启动。本人确认时继续 --apply。", 3)
    require(state == inventory(lay) and not present(lay.private / "disabled"), "conflict", "启动状态变化，请复核。")
    if state["task"] == "absent":
        for mode in ("check", "install"):
            # Process scope only, with enterprise Group Policy still taking precedence.
            ps(["-ExecutionPolicy", "RemoteSigned", "-File", lay.app / "v13_service.ps1",
                "-Mode", mode], "task", lay)
    elif state["task"] == "ready":
        ps(["-Command", "$ErrorActionPreference='Stop';Start-ScheduledTask -TaskPath '\\' -TaskName $env:BRIDGE_TASK"],
           "task", lay)
    require(inventory(lay)["task"] in ("queued", "running"), "task", "任务已注册，启动尚未确认。", 3)
    require(startup(lay, install=True), "startup", "无法确认托盘自启。")
    if state["tray"] == "absent":
        subprocess.Popen([str(lay.exe), "--tray"], cwd=lay.app, env=runtime_env(),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def owner_steps(lay):
    require(run_module(lay, "alpha_test", allowed=(0, 3)) == 0, "alpha_listener",
            "请确认 Alpha.exe 在指定路径、已登录、API 和消息推送已开启，且仅监听 127.0.0.1:5031。", 3)
    pair(lay)
    require(run_module(lay, "identity", allowed=(0, 4)) == 0, "identity",
            "无法核实原配对或凭据轮换状态。请先核查设备授权，不要重复配对。")
    if not present(lay.private / "policy.dpapi"):
        require(run_module(lay, "alpha", gui=True, allowed=(0, 3)) == 0, "alpha",
                "尚未核实 Alpha 和回流绑定。请在本人账号先收到一条 ClawBot 回复，再继续 --apply。", 3)
        command([lay.py, *FLAGS, lay.app / "v13_local.py"], "scope", cwd=lay.app, timeout=None)
        require(present(lay.private / "policy.dpapi"), "scope", "尚未保存本人同意的范围，请继续 --apply。", 3)
    if not present(lay.private / "personal.dpapi"):
        code = run_module(lay, "personal", gui=True, allowed=(0, 3, 4))
        require(code != 4, "personal", "授权、凭据轮换或收件人未能安全核实，请保留记录并核查原授权。")
        require(code == 0, "personal",
                "请在本机核对已绑定的专用旁聊、网络和本人账号，再继续 --apply。", 3)


def execute(lay, apply, checks):
    state = inventory(lay)
    guard_state(lay, state)
    files, marker = sources(lay)
    fresh = not safe(lay.manifest)
    if not fresh:
        require(read(lay.manifest) == marker, "source", "安装来源、路径或版本不同。已保留现有安装。")
        secure(lay, False)
        if present(lay.app):
            verify_app(lay, files)
    paired = safe(lay.private / "device.dpapi")
    checks.update(source=True, installed=not fresh, alpha_exe=safe(lay.alpha) and lay.alpha.is_file(),
                  model_files=model_files(lay), ble=paired or kit_files(lay), paired=paired,
                  sdk=not fresh and sdk_ready(lay), app=present(lay.app),
                  task=state["task"] == "running", startup=state["startup"], tray=state["tray"] == "running")
    require(checks["alpha_exe"], "alpha_exe", "请安装或指定可信 Alpha.exe 路径。", 3)
    require(checks["model_files"], "model", "请先在相同根目录完成本机 NPU 模型准备和验证。", 3)
    require(checks["ble"], "ble", "请先准备固定版本的 BLE 工具和独立虚拟环境。", 3)
    if fresh:
        require(apply, "install", "准备条件满足。请在本人 Windows 桌面继续 --apply。", 3)
        secure(lay, True)
        create(lay.manifest, marker)
        checks["installed"] = True
    folders(lay, apply)
    if apply:
        prepare_sdk(lay)
        if not checks["app"]:
            build_app(lay, files)
        run_module(lay, "sdk_test", gui=True)
        if not present(lay.release / "sdk-ok"):
            create(lay.release / "sdk-ok", SDK_HASH.encode())
        checks.update(sdk=True, app=True)
        owner_steps(lay)
    require(checks["sdk"] and checks["app"] and safe(lay.release / "sdk-ok"),
            "install", "本机程序和 SDK 尚未就绪，请继续 --apply。", 3)
    for name in ("device", "policy", "personal"):
        checks[name] = safe(lay.private / (name + ".dpapi"))
        require(checks[name], name, "尚有本人授权环节未完成，请在本机继续 --apply。", 3)
    run_module(lay, "verify")
    checks.update(paired=True, binding=True)
    started = apply and activate(lay)
    if started:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and not local_health(lay):
            time.sleep(3)
    state = inventory(lay)
    checks.update(task=state["task"] == "running", startup=state["startup"], tray=state["tray"] == "running",
                  healthy=local_health(lay))
    require(all(checks.values()), "health",
            "尚未核实托盘、在线心跳、NPU、即时与兜底状态。等待预热后只读复查，勿重复配对。", 3)


def environment(root, alpha):
    root = windows_path(root)
    alpha = windows_path(alpha, alpha=True)
    require(os.name == "nt" and sys.version_info >= (3, 12) and sys.maxsize > 2**32
            and sys.implementation.name == "cpython" and sys.flags.isolated and sys.dont_write_bytecode
            and sys.flags.utf8_mode, "platform", "请在 Windows 使用 64 位 CPython 3.12+ 和 -I -B -X utf8。", 3)
    require(root not in SOURCE.parents and SOURCE.parent not in root.parents and root != SOURCE.parent,
            "paths", "运行目录和代码仓库不能相互包含。", 2)
    for p in (root, alpha):
        require(ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(p.anchor)) == 3,
                "paths", "要求本机固定磁盘。", 2)
        path = Path(p)
        safe(path)
        require(path.resolve() == path, "paths", "路径不能包含别名、链接或重定向。", 2)
    import tkinter  # noqa: F401 - check Tk is installed without opening a window
    return Layout(Path(root), Path(alpha))


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        raise Stop("arguments", "用法见 --help。只接受路径与开关，请勿输入令牌、账号或会话标识。", 2)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = Arguments(allow_abbrev=False, description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--alpha-exe", default=ALPHA_EXE)
    parser.add_argument("--apply", action="store_true", help="在当前用户的交互桌面安装或继续")
    parser.add_argument("--json", action="store_true")
    checks = {}
    try:
        options = parser.parse_args(argv)
        lay = environment(options.root, options.alpha_exe)
        with installer_lock() if options.apply else contextlib.nullcontext():
            execute(lay, options.apply, checks)
        result = Stop("ready", "本机分析、托盘和提醒通道已就绪。微信实收、日报和云端任务仍需单独核验。", 0)
    except Stop as exc:
        result = exc
    except KeyboardInterrupt:
        result = Stop("interrupted", "安装已中断，保留当前进度，请先只读检查。")
    except Exception:
        result = Stop("failed", "本机检查或安装失败。请检查权限、网络和依赖，未回显私有错误内容。", 4)
    summary = dict(status={0: "ready", 2: "invalid", 3: "pending", 4: "blocked"}[result.code],
                   step=result.step, message=result.message, checks=checks)
    print(json.dumps(summary, ensure_ascii=False) if "--json" in argv else f"[{result.step}] {result.message}")
    return result.code


if __name__ == "__main__":
    sys.exit(main())
