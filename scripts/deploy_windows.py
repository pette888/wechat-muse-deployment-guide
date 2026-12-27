"""Coordinate existing installers. The user's files and live services are the source of truth."""
from pathlib import Path
import json
import os

import alpha_setup as alpha
import ble_setup as ble
import npu_setup as npu
import owner_setup as owner
import ssh_setup as ssh
import transfer
import windows_setup as win
from windows_setup import Stop, require


def default_root():
    drive = Path("D:/")
    local = Path(os.environ["LOCALAPPDATA"]) / "MuseBridge"
    alternate = drive / "MuseBridge"
    def managed(path):
        return any(win.safe(path / marker) for marker in
                   (owner.FOLDER, ble.PRIVATE, Path("outputs/data") / win.RELEASE, npu.DEST))
    has_other = drive.is_dir() and managed(alternate)
    if managed(local):
        require(not has_other, "selection", "发现两处既有部署。仅在核实原目录后使用 --root 指定。", 3)
        return str(local)
    if has_other or drive.is_dir() and os.access(drive, os.W_OK):
        return str(drive / "MuseBridge")
    return str(local)


HARDWARE = r"""
$ErrorActionPreference='Stop'
$list=@(Get-CimInstance -ClassName Win32_PnPEntity)
$npu=@($list | Where-Object { $_.Status -eq 'OK' -and
    ($_.Service -eq 'npu' -or $_.Name -like 'Intel*AI Boost*') })
$radio=@($list | Where-Object { $_.Status -eq 'OK' -and
    $_.DeviceID -like 'USB\VID_8087&PID_0033\*' -and $_.Service -eq 'BTHUSB' })
@{npu=($npu.Count -gt 0);radio=($radio.Count -eq 1)} | ConvertTo-Json -Compress
"""


class Deployment:
    def __init__(self, args, checks, progress):
        self.args, self.checks, self.progress = args, checks, progress
        self.desktop = owner.Desktop(args.interactive)
        self.remote = None
        self.apply = args.apply
        self.root = Path(args.root or default_root())
        self.lay = None
        self.state = None
        self.active = False
        self.selected = None

    def inventory(self):
        # Reject other live or partially managed installations before changing either machine.
        raw = self.args.root or str(self.root)
        self.root = ble.validate_root(raw)
        if self.args.messaging_only:
            ssh.system_ssh()
            return
        # Discovery has not run yet. The inventory placeholder must also work without a D: drive.
        self.lay = win.environment(raw, self.args.alpha_exe or str(self.root / "Alpha.exe"))
        self.state = win.inventory(self.lay)
        win.guard_state(self.lay, self.state)
        self.active = self.state["tray"] == "running" or self.state["task"] in ("running", "queued")
        self.checks["managed"] = win.safe(self.lay.manifest)
        self.checks["paired"] = win.safe(self.lay.private / "device.dpapi")
        self.checks["running"] = self.active
        ssh.system_ssh()
        if not self.checks["managed"]:
            self.hardware()

    def hardware(self):
        # Preflight a first install before downloading the model. OpenVINO still verifies execution.
        detected = json.loads(win.ps(["-Command", HARDWARE], "hardware", self.lay))
        require(all(type(detected.get(k)) is bool for k in ("npu", "radio")), "hardware",
                "未能确认 Intel NPU 和蓝牙设备。", 3)
        self.checks.update(npu_detected=detected["npu"], radio_detected=detected["radio"])
        if detected["npu"] and detected["radio"]:
            return
        if self.desktop.interactive and self.desktop.offer_messaging():
            self.args.messaging_only = True
            self.checks["messaging_only"] = True
            return
        raise Stop("hardware", "首次分析配对需可用 Intel NPU 和 8087:0033 原驱动蓝牙。"
                   "可核对驱动，或用 --messaging-only 仅部署微信收发。")

    def target(self):
        old = owner.profile(self.root)
        supplied = self.args.server
        if supplied:
            info = dict(server=supplied, port=self.args.port or 22, key=self.args.key)
            require(not old or info == old, "binding_changed",
                    "所选主机、端口或密钥位置与原目标不符。请核对，未自动改绑。")
        elif old:
            info = old
        elif self.desktop.interactive:
            info = self.desktop.choose_server()
        else:
            raise Stop("server", "需要本人选择已有 Linux 服务器。用 --apply --interactive 从这里继续。")
        self.remote = ssh.Remote(**info)
        self.progress("ssh", "正在核对已选服务器的主机身份、配对与运行状态。")
        result = self.remote.check()
        if result[0] == "ssh" and self.desktop.interactive:
            self.desktop.confirm("ssh", "自动连接未成功。请先从服务器控制台核实主机名和 SSH 指纹。\n"
                "即将打开单独窗口验证登录。只有指纹一致才确认，指纹变化请停止。\n"
                f"{self.remote.server}  端口 {self.remote.port}")
            code, _ = self.remote.call("exit 0", console=True, trust=True, timeout=None)
            require(code == 0, "ssh", "SSH 未通过验证。请检查主机指纹、公钥登录和端口。", 3)
            result = self.remote.check()
        require(result[0] != "ssh", "ssh", "未连通。请核实 SSH 主机指纹、密钥与端口。", 3)
        self.checks["ssh"] = True
        if not old and self.apply and self.desktop.interactive and result[0] != "blocked":
            self.desktop.confirm("profile", f"确认使用本人控制的服务器 {info['server']}  端口 {info['port']}？\n"
                "本机加密保存该目标和密钥路径，供断点继续。缺少服务时将准备独立环境。\n"
                "传送配对文件前会另行确认。")
            owner.store_profile(self.root, info)
        return result

    def install_packages(self, result):
        # Python may have to be installed before other missing packages can be discovered.
        requested = set()
        while result[0] == "dependencies" and self.apply and self.desktop.interactive:
            names = result[2]
            require(not requested.intersection(names), "packages", "系统依赖仍未满足，保留现场等待核查。", 3)
            command = ssh.apt_command(names)
            self.desktop.confirm("packages", "将在本人指定的 Debian/Ubuntu 主机更新包索引并安装缺少的包。\n"
                + "、".join(names) + "\n如需 sudo 口令，仅在单独终端输入。")
            code, _ = self.remote.call(command, console=True, timeout=None)
            require(code == 0, "packages", "系统依赖安装未完成。请在目标服务器核查 apt 权限和网络。", 3)
            requested.update(names)
            result = self.remote.check()
        return result

    def migrate(self):
        # The owner can select their pre-existing kit. Never mistake the analysis vault for it.
        owner.check_transfer(self.root, self.remote)
        self.desktop.confirm("transfer", "所选服务器目前没有微信桥配对目录。请确认这是本人唯一的目标主机，"
            "其他设备未使用同一身份、旧桥已停。\n使用已有收发配对，或在下一步首次配对。")
        phase = ble.messaging_state(self.root / ble.PRIVATE)
        source = self.root / ble.PRIVATE / "muse"
        if phase == "new":
            from tkinter import messagebox, filedialog
            parent = self.desktop.window()
            existing = messagebox.askyesnocancel("已有收发身份",
                "以前配过微信收发设备吗？\n是 → 选择原配对目录，不会重新配对。\n"
                "否 → 准备工具并为新收发设备配对。请先按蓝牙指南备份驱动。\n"
                "不确定请取消并保留现场。", parent=parent, default="cancel")
            require(existing is not None, "transfer", "等待本人核对既有收发设备。", 3)
            if existing:
                path = filedialog.askdirectory(parent=parent, mustexist=True, title="选择原收发身份目录")
                require(path and Path(path).is_absolute(), "transfer", "未选取配对文件夹。", 3)
                source = Path(path)
                require(source != self.root and self.root not in source.parents and
                        source != win.SOURCE.parent and win.SOURCE.parent not in source.parents,
                        "transfer", "只接受独立的原收发身份目录，不能使用本机分析目录或代码仓库。")
        if source == self.root / ble.PRIVATE / "muse":
            self.progress("ble", "核实收发身份和蓝牙工具。已有有效配对时不会再次广播。")
            evidence = {}
            ble.execute(self.root, True, True, evidence)
            require(evidence.get("messaging") is True, "messaging", "尚未确认收发身份和蓝牙恢复。", 3)
        self.desktop.confirm("transfer", f"仅向 {self.remote.server}  端口 {self.remote.port} 传送以下三份凭据？\n"
            "identity.json、pairing.json 和 sdk_token。\n"
            "服务器和它的备份将可访问收发身份。不会传送微信库、分析设备或 SSH 私钥。")
        # Validate exactly the bytes to be sent before reserving a one-time transfer.
        packet = transfer.payload(source)
        require(self.remote.check()[0] == "transfer", "remote_changed", "远端状态已变化，停止迁移。")
        owner.check_transfer(self.root, self.remote, claim=True)
        transfer.send_prepared(packet, self.remote)
        self.checks["transferred"] = True

    def bridge(self, initial):
        result = self.install_packages(initial)
        if self.apply and result[0] in ("install", "transfer", "bind", "start"):
            self.progress("linux", "正在核实并准备 Linux 收发桥及其独立环境。")
            if result[0] == "transfer" and self.desktop.interactive:
                owner.check_transfer(self.root, self.remote)
            result = self.remote.apply()
            if result[0] == "transfer" and self.desktop.interactive:
                self.migrate()
                result = self.remote.apply()
            if result[0] == "bind" and self.desktop.interactive:
                self.desktop.confirm("bind", "将在单独的私人终端继续。\n首次可输入 NEW 新建旁聊，"
                    "或使用已有的本人收发专用旁聊。核对目标并按提示扫码。\n不要把二维码、回执或凭据发给部署助手。")
                result = self.remote.apply(private=True)
        stage, reason, missing = result
        self.checks["linux"] = stage == "healthy"
        if stage == "blocked":
            raise Stop("linux_" + reason, "远端已有实例、绑定或安装检查未通过。请按 Linux 手册核查，未自动停服或重绑。", 4)
        if stage != "healthy":
            advice = {"dependencies": "待安装系统依赖 " + "、".join(missing),
                      "transfer": "需要本人确认收发身份与迁移目标。",
                      "bind": "需要在本人私人终端核对收发旁聊和微信绑定。",
                      "install": "待准备 Linux 软件。", "start": "现有桥尚未启动。",
                      "ssh": "SSH 连接未确认。"}
            raise Stop("linux_" + stage, advice[stage] + " 在本人设备使用 --apply --interactive 继续。")
        if self.desktop.interactive and not self.args.messaging_only and not win.safe(self.lay.home / "settings.bin"):
            self.desktop.confirm("first_reply", "收发桥已在线。请在本人微信对 ClawBot 说一句简单的话，"
                    "看到回复再点确定。\n稍后用该会话排除提醒回流。")

    def find_alpha(self):
        raw, explicit = str(self.root), self.args.alpha_exe
        base, option = alpha.paths(raw, explicit)
        try:
            alpha.prepare(base, option, self.apply and not self.active, {})
        except alpha.Stop as exc:
            if not self.desktop.interactive or self.active or exc.step not in ("install", "api", "start"):
                raise
            self.desktop.alpha_window(base, exc.step, exc.message)
        self.selected = alpha.ready_exe(raw, explicit)
        self.lay = win.environment(raw, str(self.selected))
        self.checks["alpha"] = True

    def local(self):
        # Check before applying. Never launch a second inference worker on a healthy installation.
        lay = self.lay
        local = {}
        try:
            win.execute(lay, False, local)
        except Stop as exc:
            if exc.code != 3:
                raise
            if not self.apply or self.active and all(local.get(k) for k in ("task", "tray", "startup")):
                raise
            if self.active:
                require(exc.step == "health" and local.get("binding") and self.desktop.interactive,
                        "existing", "已发现运行中的组件。请核对原安装，不重装、不重新配对。", 3)
            else:
                self.progress("model", "准备千问隐私模型并用虚构文本验证实际 NPU 推理。首次下载可能需要几分钟。")
                metrics = {}
                npu.prepare(lay.model, True, metrics)
                require(metrics.get("inference") is True, "model", "未核实 NPU 推理，分析尚未启动。")
                self.checks.update(inference=True, model_files=True)
                if not win.safe(lay.private / "device.dpapi"):
                    self.progress("ble", "核验并准备分析设备使用的蓝牙工具。")
                    ble.execute(self.root, True, False, {})
                    self.checks["ble"] = True
            require(self.desktop.interactive, "owner", "软件已准备。首次配对和授权请在本人 Windows 桌面继续。", 3)
            self.progress("windows", "正在核验并配置本机分析、本人授权与登录启动。")
            local = {}
            win.execute(lay, True, local)
        self.record_local(local)
        self.checks["windows"] = True

    def record_local(self, local):
        for key in ("sdk", "model_files", "ble", "task", "startup", "tray", "binding", "paired", "healthy"):
            if key in local:
                self.checks[key] = local[key]
        if local.get("healthy"):
            self.checks.update(running=True, managed=True)

    def run(self):
        self.progress("inventory", "检查原有程序、设备、启动项与安装目录。")
        self.checks["messaging_only"] = self.args.messaging_only
        self.inventory()
        local_problem = None
        if not self.args.messaging_only:
            # A missing or unsupported Alpha never changes an existing bridge.
            self.progress("alpha", "查找 Alpha 并检查本机接口。首次需要时准备官方安装包。")
            try:
                self.find_alpha()
            except alpha.Stop as exc:
                if self.checks.get("managed") or exc.code != 3 or self.desktop.interactive:
                    raise
                self.checks["alpha"] = False
                local_problem = exc
            if self.selected:
                # Validate source, paths and current installation before remote changes.
                local_checks = {}
                try:
                    win.execute(self.lay, False, local_checks)
                except Stop as exc:
                    if exc.code != 3 or exc.step in ("desktop", "paused") or self.active and (
                            exc.step != "health" or not local_checks.get("binding")):
                        raise
                    local_problem = exc
                else:
                    self.checks["windows"] = True
                finally:
                    self.record_local(local_checks)
        if (local_problem and not self.args.server and not self.desktop.interactive
                and owner.profile(self.root) is None):
            raise local_problem
        status = self.target()
        if local_problem and not self.selected:
            self.checks["linux"] = status[0] == "healthy"
            if status[0] != "blocked":
                raise local_problem
        self.bridge(status)
        if self.args.messaging_only:
            return "bridge", "已核实 Linux 收发桥在线。请在本人微信核对双向消息。"
        if local_problem and not self.apply:
            raise local_problem
        # Use only the verified SSH pipe, never CLI, clipboard, environment variables or logs.
        sid = self.remote.route()
        owner.match_route(self.lay, sid, self.apply and self.desktop.interactive)
        if not self.checks.get("windows"):
            self.local()
        require(self.remote.check()[0] == "healthy" and self.remote.route() == sid,
                "remote_changed", "收发状态或目标发生变化，停止并保留原绑定。")
        owner.match_route(self.lay, sid, False)
        self.checks["route_match"] = True
        if self.apply:
            owner.write_templates(self.lay)
            self.checks["templates"] = True
            if self.desktop.interactive and local_problem:
                self.desktop.show_tasks(self.lay)
        return "services", ("本机分析、Linux 收发与绑定核验通过。"
                + ("已生成本机任务模板。" if self.apply else "")
                + "云端任务与本人微信实收仍须分别核验。")


def run(args, checks, progress):
    import contextlib
    instance = Deployment(args, checks, progress)
    try:
        with win.installer_lock() if args.apply else contextlib.nullcontext():
            return instance.run()
    finally:
        instance.desktop.close()
