"""Prepare the Windows BLE kit. Optionally pair a new, separate messaging gadget."""
import argparse
import concurrent.futures
import contextlib
import ctypes
import json
import logging
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
import urllib.request

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import windows_setup as windows
from windows_setup import Stop, command, digest, read, require, safe

REV = "8cf4ed0df7c04cf3a7bcd66aecbd14045db5c6d5"
SOURCE = "https://raw.githubusercontent.com/mayaakarin/muse-gadget-windows-ble-pairing/" + REV
MANIFEST = HERE.parent / "local-bridge/v6_pair_hashes.json"
MANIFEST_SHA = "68a93a804f9bc80a9d5e153d4a44e0600688636161a22526c8ffe59c895b3bfe"
EXTRA = {"LICENSE": "0353a8ae950232a70f0379a4b8a10b661b2f3e3a598e9411332fc0d4f98947fa",
         "requirements.txt": "47e82347c0fc491fee6e6978a47d3b7e55f6fe66caf9ca2513ebf1dd92054adb"}
PINS = HERE / "ble-requirements.txt"
PINS_SHA = "4379111d99102bbc6a4257ed3c6cb349def6205402e15dd7ad83b402ad362af4"
FLAGS = ["-I", "-B", "-X", "utf8"]
PAIR = Path("tools/muse-ble/pair")
PY = Path(".venv/Scripts/python.exe")
SITE = Path(".venv/Lib/site-packages")
PRIVATE = Path("private/messaging")
TRIO = {"identity.json", "pairing.json", "sdk_token"}


def locked_files():
    require(safe(PINS) and safe(MANIFEST), "source", "请使用包含依赖清单和蓝牙校验表的完整仓库。", 3)
    manifest = json.loads(read(MANIFEST))
    pins = read(PINS).replace(b"\r\n", b"\n")
    require(digest(json.dumps(manifest, sort_keys=True).encode()) == MANIFEST_SHA
            and digest(pins) == PINS_SHA, "source", "蓝牙工具校验表或锁文件与脚本不匹配。")
    return manifest, pins


def check_bytes(name, data, manifest):
    canonical = data.replace(b"\r\n", b"\n")
    if name in manifest:
        # v6_pair.py and the original Windows kit hash the CRLF representation.
        canonical = canonical.replace(b"\n", b"\r\n")
        expected = manifest[name]
    else:
        expected = EXTRA[name]
    require(digest(canonical) == expected, "integrity", "蓝牙工具文件校验失败。")
    return canonical


def fetch_sources(dest, manifest):
    def fetch(name):
        try:
            with urllib.request.urlopen(SOURCE + "/" + name, timeout=45) as stream:
                require(stream.geturl().startswith("https://"), "download", "下载要求 HTTPS。")
                data = stream.read(1024 * 1024 + 1)
        except OSError:
            raise Stop("download", "无法取得固定版蓝牙工具，请检查公开下载源。") from None
        normalized = check_bytes(name, data, manifest)
        path = dest / name
        with path.open("xb") as output:
            output.write(normalized)

    (dest / "musegadget").mkdir(parents=True)
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        list(pool.map(fetch, [*manifest, *EXTRA]))


def check_sources(pair, manifest):
    require(safe(pair / "musegadget") and (pair / "musegadget").is_dir(),
            "kit", "已有工具目录不完整，未覆盖。")
    actual = {"pair_bumble.py", *("musegadget/" + p.name for p in (pair / "musegadget").glob("*.py"))}
    require(actual == set(manifest), "kit", "蓝牙工具源码和固定版本不一致。")
    for name in [*manifest, *EXTRA]:
        check_bytes(name, read(pair / name), manifest)
    for folder in (pair, pair / "musegadget"):
        require(not any(p.suffix.lower() in (".pyd", ".pyc", ".dll") for p in folder.iterdir()),
                "kit", "蓝牙工具目录存在额外的本机模块。")


def check_env(pair, pins):
    require(safe(pair / PY) and (pair / PY).is_file() and safe(pair / SITE)
            and (pair / SITE).is_dir(), "venv", "蓝牙虚拟环境不完整，保留原目录。")
    cfg = read(pair / ".venv/pyvenv.cfg").decode("utf8").lower()
    require("include-system-site-packages = false" in cfg, "venv", "请使用独立虚拟环境。")
    for line in pins.decode("ascii").splitlines():
        package, version = line.split()[0].split("==")
        meta = pair / SITE / (package.replace("-", "_") + "-" + version + ".dist-info") / "METADATA"
        require(safe(meta) and meta.is_file(), "venv", "已有蓝牙依赖版本与锁文件不一致。")
    for name in ("musegadget", "pair_bumble"):
        require(not any(p.name.lower().split(".")[0] == name for p in (pair / SITE).iterdir()),
                "venv", "虚拟环境内有同名配对模块，已停止。")


SMOKE = """
import pathlib, sys, tkinter, bumble, libusb_package, usb1, usb, cryptography
pair = pathlib.Path(sys.argv[1])
sys.path.append(str(pair))
import pair_bumble, musegadget
if (pathlib.Path(pair_bumble.__file__).resolve() != pair / 'pair_bumble.py' or
    pathlib.Path(musegadget.__file__).resolve() != pair / 'musegadget/__init__.py'):
    raise ValueError('origin')
pair_bumble.tls.client_context()
"""


def tools_env():
    allowed = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT",
               "PROGRAMFILES", "PROGRAMFILES(X86)", "COMMONPROGRAMFILES", "PROGRAMDATA",
               "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "NUMBER_OF_PROCESSORS",
               "PROCESSOR_ARCHITECTURE", "HOMEDRIVE", "HOMEPATH"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    return dict(env, PATH=str(windows.system_dir()), PIP_CONFIG_FILE=os.devnull)


def provision_kit(pair, manifest, pins):
    # Download and verify every wheel before creating a non-relocatable venv.
    pair.parent.mkdir(parents=True, exist_ok=True)
    require(safe(pair.parent), "paths", "工具目录异常。")
    with tempfile.TemporaryDirectory(prefix=".ble-", dir=pair.parent) as directory:
        stage = Path(directory)
        if not safe(pair):
            fetch_sources(stage / "pair", manifest)
            check_sources(stage / "pair", manifest)
        wheels = stage / "wheels"
        requirements = stage / "requirements.txt"
        requirements.write_bytes(pins)
        pip = [*FLAGS, "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-cache-dir", "--no-input"]
        strict = ["--only-binary=:all:", "--require-hashes", "-r", requirements]
        command([sys.executable, *pip, "download", "--index-url", "https://pypi.org/simple",
                 "--dest", wheels, *strict], "wheels", cwd=stage, env=tools_env(), timeout=600)
        if (stage / "pair").exists():
            (stage / "pair").rename(pair)
        check_sources(pair, manifest)
        require(not safe(pair / ".venv"), "conflict", "已有虚拟环境，未覆盖。")
        command([sys.executable, *FLAGS, "-m", "venv", "--copies", pair / ".venv"],
                "venv", cwd=stage, env=tools_env(), timeout=180)
        command([pair / PY, *pip, "install", "--no-index", "--find-links", wheels, "--no-compile",
                 *strict], "install", cwd=stage, env=tools_env(), timeout=300)
    check_env(pair, pins)


def ensure_kit(pair, apply):
    manifest, pins = locked_files()
    if safe(pair):
        check_sources(pair, manifest)
    if not safe(pair / ".venv"):
        require(apply, "missing", "尚未准备蓝牙工具和独立环境，请使用 --apply。", 3)
        provision_kit(pair, manifest, pins)
    check_env(pair, pins)
    if apply:
        command([pair / PY, *FLAGS, "-c", SMOKE, pair], "imports", cwd=pair, env=tools_env())

# Restrict the transfer-ready files to the current Windows account and SYSTEM.
# The Linux bridge needs three raw files. They never enter the analysis vault.
ACL = r"""
$ErrorActionPreference = 'Stop'
$path = $env:BRIDGE_BLE_DIR
$owner = [Security.Principal.WindowsIdentity]::GetCurrent().User
$system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
if ($env:BRIDGE_BLE_CREATE -eq '1') {
  if (Test-Path -LiteralPath $path) { throw 'exists' }
  $acl = [Security.AccessControl.DirectorySecurity]::new()
  $acl.SetAccessRuleProtection($true,$false)
  $acl.SetOwner($owner)
  foreach ($sid in @($owner,$system)) {
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
      $sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
  }
  [void][IO.Directory]::CreateDirectory($path,$acl)
}
function Test-MessagingAcl($item) {
  if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'link' }
  $acl = $item.GetAccessControl()
  if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $owner.Value) { throw 'owner' }
  foreach ($ace in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
    if ($ace.IdentityReference.Value -notin @($owner.Value,$system.Value)) { throw 'acl' }
  }
  if ($item.PSIsContainer) {
    foreach ($child in (Get-ChildItem -LiteralPath $item.FullName -Force)) { Test-MessagingAcl $child }
  }
}
$top = Get-Item -LiteralPath $path -Force
if (-not $top.GetAccessControl().AreAccessRulesProtected) { throw 'inherited' }
Test-MessagingAcl $top
"""


def secure(folder, create=False):
    if create:
        require(not safe(folder), "messaging", "收发配对目录已存在，不重复配对。")
        folder.parent.mkdir(parents=True, exist_ok=True)
        require(safe(folder.parent), "paths", "私有目录异常。")
    else:
        require(safe(folder) and folder.is_dir(), "paths", "需要独立私有目录。")
    engine = windows.system_dir() / "WindowsPowerShell/v1.0/powershell.exe"
    env = dict(tools_env(), PSModulePath=str(engine.parent / "Modules"),
               BRIDGE_BLE_DIR=str(folder), BRIDGE_BLE_CREATE=str(int(create)))
    command([engine, "-NoProfile", "-NoLogo", "-NonInteractive", "-Command", ACL],
            "permissions", cwd=engine.parent, env=env, timeout=25)


def messaging_state(folder):
    """Inspect metadata only. A half-finished attempt must never initiate new pairing."""
    if not safe(folder):
        return "new"
    secure(folder)
    state = folder / "muse"
    if safe(state / "rejected.json"):
        raise Stop("rejected", "收发身份有撤销标记，请私下核查。", 4)
    require(safe(state) and state.is_dir()
            and safe(folder / "paired.flag") and (folder / "paired.flag").is_file()
            and safe(folder / "radio.txt") and (folder / "radio.txt").is_file()
            and all(safe(state / n) and (state / n).is_file()
                    and 0 < (state / n).stat().st_size <= 1048576 for n in TRIO),
            "partial", "存在未确认的收发配对记录。请先恢复蓝牙并私下核查，保留已有文件。")
    require({p.name for p in state.iterdir()} <= TRIO | {".owner.lock", ".musegadget-state"},
            "partial", "收发身份目录内存在额外状态，请私下核查。")
    if not safe(folder / "restored.flag"):
        return "restore"
    require((folder / "restored.flag").is_file(), "partial", "恢复标记异常。")
    return "ready"


def radio_service(usb):
    """Check only the exact user-selected controller, after a local button click."""
    import winreg
    require(re.fullmatch("[0-9A-Fa-f]{4}:[0-9A-Fa-f]{4}", usb), "radio", "请核对 VID 和 PID。", 3)
    vid, pid = usb.upper().split(":")
    path = rf"SYSTEM\CurrentControlSet\Enum\USB\VID_{vid}&PID_{pid}"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
        require(winreg.QueryInfoKey(key)[0] == 1, "radio", "无法唯一识别设备。", 3)
        instance = winreg.EnumKey(key, 0)
        with winreg.OpenKey(key, instance) as device:
            service = winreg.QueryValueEx(device, "Service")[0].lower()
    node, flags, issue = ctypes.c_uint32(), ctypes.c_uint32(), ctypes.c_uint32()
    cfg = ctypes.WinDLL("cfgmgr32")
    full = ctypes.c_wchar_p(rf"USB\VID_{vid}&PID_{pid}\{instance}")
    require(not cfg.CM_Locate_DevNodeW(ctypes.byref(node), full, 0)
            and not cfg.CM_Get_DevNode_Status(ctypes.byref(flags), ctypes.byref(issue), node, 0)
            and flags.value & 8 and issue.value == 0 and service,
            "radio", "所选设备没有正常启动。", 3)
    return service


def pair_new(kit, folder, usb, token, updates):
    require(not safe(folder), "partial", "已有收发记录，禁止再次配对。")
    require(kit.config._SDK_TOKEN.fullmatch(token) and radio_service(usb) == "winusb",
            "radio", "请检查令牌格式和目标设备的 WinUSB 驱动。", 3)
    secure(folder, create=True)
    state = folder / "muse"
    state.mkdir(exist_ok=False)
    secure(folder)
    with (folder / "radio.txt").open("x", encoding="ascii") as f:
        f.write(usb)
    with (state / "sdk_token").open("x", encoding="ascii") as f:
        f.write(token)
    # This callback goes to the local GUI only. No node IDs or credentials go to stdout.
    kit.print_preflight = lambda _, prepared: updates.put(prepared.identity.ble_name)
    if not kit.pair("usb:" + usb, state_dir=state, timeout_s=300, confirm=False):
        raise Stop("pair", "本次配对未确认，请恢复原驱动并核查。")
    # The pinned pair() verifies the files and their node binding before returning True.
    secure(folder)
    (folder / "paired.flag").touch(exist_ok=False)


def acknowledge_restore(folder):
    require(messaging_state(folder) == "restore", "partial", "需要完整收发记录。")
    usb = read(folder / "radio.txt", 16).decode("ascii")
    require(radio_service(usb) != "winusb", "radio", "驱动尚未恢复。", 3)
    (folder / "restored.flag").touch(exist_ok=False)


def interactive(base):
    """Run only in a private child process. Never take the SDK token from a command line."""
    import tkinter as tk
    from tkinter import messagebox
    logging.disable(logging.CRITICAL)
    base = Path(base)
    pair, folder = base / PAIR, base / PRIVATE
    require(Path(sys.executable).resolve() == (pair / PY).resolve(),
            "venv", "请在专用环境运行。")
    manifest, pins = locked_files()
    check_sources(pair, manifest)
    check_env(pair, pins)
    phase = messaging_state(folder)
    if phase == "ready":
        return 0
    root = tk.Tk()
    root.title("Muse · 微信收发桥首次配对")
    root.resizable(False, False)
    box = tk.Frame(root, padx=22, pady=18)
    box.pack()
    result = [3]
    running = [False]

    def label(text):
        return tk.Label(box, text=text, justify="left", wraplength=490)

    def close():
        if not running[0]:
            root.destroy()

    root.protocol("WM_DELETE_WINDOW", close)

    def show_restore():
        for child in box.winfo_children():
            child.destroy()
        label("收发配对已通过回读验证。请按指南恢复原蓝牙驱动，核对设备状态、原驱动与实际连接。"
              "如需重启，重启后用相同命令继续，只确认恢复。").pack()
        def confirm():
            try:
                acknowledge_restore(folder)
            except Exception:
                messagebox.showwarning("未确认", "请检查驱动是否已恢复、控制器是否唯一且正常启动。", parent=root)
                return
            result[0] = 0
            close()
        tk.Button(box, text="我已核对原驱动和蓝牙连接", command=confirm).pack(pady=10)

    if phase == "restore":
        show_restore()
        root.mainloop()
        return result[0]

    sys.path.append(str(pair))
    import pair_bumble as kit
    import musegadget
    require(Path(kit.__file__).resolve() == pair / "pair_bumble.py"
            and Path(musegadget.__file__).resolve() == pair / "musegadget/__init__.py",
            "kit", "工具模块来源不符。")
    kit.tls.client_context()
    label("只用于新的微信收发设备。若已有收发身份或 Linux 已绑定，请直接关闭。"
          "按指南为确认过的专用蓝牙控制器临时切到 WinUSB，备好有线输入设备。"
          "三份明文配对文件将保存在本机受限目录，供后续本人授权迁移。").pack()
    label("控制器 VID:PID（各四位十六进制）").pack(pady=(12, 1))
    radio = tk.Entry(box, width=20, exportselection=False)
    radio.pack()
    label("在本机输入本人 SDK Token，请勿发给 AI").pack(pady=(12, 1))
    entry = tk.Entry(box, show="*", width=48, exportselection=False)
    entry.pack()
    approved = tk.BooleanVar()
    accept = tk.Checkbutton(box, text="我已确认 Linux 等待首次迁移，且没有既有收发身份。", variable=approved)
    accept.pack(pady=8)
    status = label("")
    status.pack()
    updates = queue.Queue()

    def execute(usb, token):
        try:
            pair_new(kit, folder, usb, token, updates)
            updates.put(True)
        except Exception:
            updates.put(False)

    def poll():
        while not updates.empty():
            event = updates.get()
            if isinstance(event, str):
                status.configure(text="请在手机 Muse 中核对并添加 " + event + "，如询问网络请选当前连接。")
            else:
                running[0] = False
                if event:
                    show_restore()
                else:
                    status.configure(text="配对未确认。请恢复原蓝牙驱动，保留已有记录，核查后再操作。")
                return
        root.after(250, poll)

    def start():
        usb, token = radio.get().strip().lower(), entry.get().strip()
        if not approved.get() or not kit.config._SDK_TOKEN.fullmatch(token):
            status.configure(text="请确认首次部署条件并检查令牌格式。")
            return
        try:
            if radio_service(usb) != "winusb":
                raise ValueError()
        except Exception:
            status.configure(text="请核对 VID:PID、唯一控制器与 WinUSB 驱动。尚未配对。")
            return
        running[0] = True
        entry.delete(0, tk.END)
        for child in (radio, entry, accept, button):
            child.destroy()
        status.configure(text="正在等待手机配对，最长约五分钟。结束后请恢复蓝牙。")
        threading.Thread(target=execute, args=(usb, token), daemon=True).start()
        root.after(250, poll)

    button = tk.Button(box, text="开始首次配对", command=start)
    button.pack(pady=8)
    root.mainloop()
    return result[0]

def open_window(base):
    code = ("import runpy,sys;"
            "sys.exit(runpy.run_path(sys.argv[1])['interactive'](sys.argv[2]))")
    # No command-line token, GUI credentials, or transcribed SDK output.
    child = subprocess.run([base / PAIR / PY, *FLAGS, "-c", code, Path(__file__).resolve(), base],
                           cwd=base / PAIR, env=tools_env(), stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    require(child.returncode in (0, 3), "window", "本机配对窗口异常。请先核查现有状态并恢复蓝牙。")


def execute(base, apply, messaging, checks):
    phase = messaging_state(base / PRIVATE) if messaging else None
    if phase == "ready":
        checks["messaging"] = True
        return "messaging", "已有独立收发身份和恢复确认，未重新配对。请按迁移步骤继续。"
    ensure_kit(base / PAIR, apply)
    checks["kit"] = True
    if not messaging:
        return "kit", "蓝牙工具和专用环境已准备。本次没有发起配对。"
    if apply:
        open_window(base)
        phase = messaging_state(base / PRIVATE)
    if phase == "restore":
        raise Stop("restore", "收发配对已保存，请恢复蓝牙后使用相同命令确认。")
    require(phase == "ready", "messaging", "尚无收发身份。仅限首次迁移且无旧身份时在本人桌面继续。", 3)
    checks["messaging"] = True
    return "messaging", "收发身份和恢复确认已保存。未执行传输。"


def validate_root(value):
    root = windows.windows_path(value)
    require(os.name == "nt" and sys.implementation.name == "cpython" and 12 <= sys.version_info.minor <= 14
            and sys.version_info.major == 3 and sys.maxsize > 2**32 and sys.flags.isolated
            and sys.dont_write_bytecode and sys.flags.utf8_mode, "platform",
            "请使用 Windows x64 CPython 3.12 至 3.14 和 -I -B -X utf8。", 3)
    require(not ctypes.windll.shell32.IsUserAnAdmin(), "platform", "请以普通桌面用户运行。", 3)
    require(ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root.anchor)) == 3
            and root != HERE.parent and root not in HERE.parents and HERE.parent not in root.parents,
            "paths", "请使用独立于仓库的本地固定磁盘目录。", 2)
    base = Path(root)
    safe(base)
    require(base.resolve() == base, "paths", "不接受路径别名或重定向。", 2)
    return base


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        raise Stop("arguments", "只接受 --root、--apply、--messaging、--json。请勿传入令牌。", 2)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = Arguments(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", required=True)
    parser.add_argument("--messaging", action="store_true", help="仅供没有旧收发身份的首次迁移")
    parser.add_argument("--apply", action="store_true", help="安装工具，与 --messaging 合用时打开私人配对窗口")
    parser.add_argument("--json", action="store_true")
    checks = dict(kit=False, messaging=False)
    try:
        args = parser.parse_args(argv)
        base = validate_root(args.root)
        with windows.installer_lock() if args.apply else contextlib.nullcontext():
            step, message = execute(base, args.apply, args.messaging, checks)
        code = 0
    except Stop as exc:
        code, step, message = exc.code, exc.step, exc.message
    except (Exception, KeyboardInterrupt):
        code, step, message = 4, "setup", "准备中断或环境异常。保留原状态，如已切换蓝牙请先恢复。"
    status = {0: "ready", 2: "invalid", 3: "pending", 4: "blocked"}[code]
    if "--json" in argv:
        print(json.dumps(dict(status=status, step=step, message=message, checks=checks), ensure_ascii=False))
    else:
        print(f"[{step}] {message}")
    return code


if __name__ == "__main__":
    sys.exit(main())
