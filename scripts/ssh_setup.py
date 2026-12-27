"""Run the Linux installer on one owner-selected, host-verified OpenSSH destination."""
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shlex
import stat
import subprocess
import sys
import uuid

from windows_setup import Stop, read, require, runtime_env, safe, system_dir
import remote_loader

HERE = Path(__file__).resolve().parent
SYSTEM = ("python3", "ca-certificates", "git", "python3-venv", "tmux", "ffmpeg", "libgomp1")
SSH_TARGET = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}@[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
# No remote string, banner, counter value or output can become a command or a log line.
STAGES = {"install": 2, "transfer": 2, "bind": 2, "start": 2, "dependencies": 2,
          "blocked": 1, "healthy": 0}
KNOWN_REASONS = frozenset("""
unsafe_path unsafe_permissions invalid_file helper_conflict unsafe_settings setup_busy
process_check_denied tmux_unreachable invalid_heartbeat invalid_counters partial_transfer
rejected bad_pairing partial_binding bad_session bad_owner changed_binding old_state
existing_or_starting inspect_delivery existing_install clone_failed checkout_failed
different_revision modified_checkout git_failed venv_failed pip_failed dependencies_broken
version_mismatch bridge_unavailable source_mismatch start_failed check_start install_packages
apply_required pairing_required private_terminal confirm_existing not_confirmed
probe_failed login_failed first_chat_review first_chat_stopped connected interrupted_or_invalid
private_terminal_required
""".split())


def validate_target(server, port, key):
    require(type(server) is str and SSH_TARGET.fullmatch(server) and ".." not in server.split("@")[-1]
            and type(port) is int and 1 <= port <= 65535, "server", "请核对本人 Linux 账号、主机与端口。", 2)
    if key is not None:
        name = PureWindowsPath(key)
        require(name.is_absolute() and re.fullmatch("[a-zA-Z]:", name.drive)
                and ".." not in name.parts and not re.search(r'[\x00-\x1f"%*?<>|]', str(key))
                and ":" not in str(key)[2:] and name.suffix.lower() != ".pub",
                "key", "请选择本机 SSH 私钥文件，勿传入私钥内容。", 2)
        p = Path(key)
        require(safe(p) and p.is_file() and 0 < p.stat().st_size < 1048576,
                "key", "指定的 SSH 私钥路径不可用。", 3)


def files():
    return {n: read(HERE / n).decode("utf-8").replace("\r\n", "\n") for n in remote_loader.NAMES}


def loader(mode, tag=""):
    require(mode == "route" and not tag or mode in ("stage", "apply", "private")
            and re.fullmatch("[0-9a-f]{64}", tag), "source", "远程步骤无效。")
    code = read(HERE / "remote_loader.py").decode("utf-8").replace("\r\n", "\n")
    return "exec /usr/bin/python3 -I -B -X utf8 -c " + shlex.quote(code) + " " + mode + (
        " " + tag if tag else "")


def parse_status(code, raw):
    require(len(raw) < 4096, "remote_status", "未得到可核验的服务器状态。")
    try:
        obj = json.loads(raw)
        stage, reason = obj["stage"], obj["reason"]
        missing = obj.get("missing", [])
        good = (type(obj["ok"]) is bool and obj["ok"] == (code == 0) and STAGES[stage] == code
                and reason in KNOWN_REASONS and type(missing) is list and len(missing) <= len(SYSTEM)
                and all(x in SYSTEM for x in missing) and bool(missing) == (stage == "dependencies"))
        if stage == "healthy":
            good = good and reason == "connected"
        if stage == "transfer":
            good = good and reason == "pairing_required"
        if not good:
            raise ValueError()
    except (ValueError, TypeError, KeyError, RecursionError):
        raise Stop("remote_status", "未得到可核验的服务器状态，原始输出未回显。", 4) from None
    return stage, reason, tuple(missing)


def apt_command(names):
    require(names and all(n in SYSTEM for n in names), "packages", "不支持的系统依赖。")
    packages = " ".join(n for n in SYSTEM if n in names)
    # Approval and any sudo password belong to the owner's private console.
    return ('set -eu; test -x /usr/bin/apt-get; '
            'if [ "$(id -u)" = 0 ]; then SUDO=""; else SUDO=/usr/bin/sudo; fi; '
            '$SUDO /usr/bin/apt-get update && '
            '$SUDO /usr/bin/apt-get install -y --no-remove --no-install-recommends ' + packages)


def system_ssh():
    # Windows components can legitimately share a hard link with WinSxS.
    # Limit that exception to the fixed OS path. Private files still require a single link.
    path = system_dir() / "OpenSSH/ssh.exe"
    require(safe(path.parent) and path.parent.is_dir(), "openssh",
            "请在 Windows 可选功能中启用 OpenSSH 客户端。", 3)
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise Stop("openssh", "请在 Windows 可选功能中启用 OpenSSH 客户端。") from None
    require(stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 1024
            and path.resolve(strict=True) == path, "openssh", "系统 SSH 路径异常，已停止。")
    return path


class Remote:
    def __init__(self, server, port=22, key=None):
        validate_target(server, port, key)
        self.server, self.port, self.key = server, port, key
        self.ssh = system_ssh()
        self.tag = None

    def args(self, command, *, console=False, trust=False):
        require(not trust or console and command == "exit 0", "ssh", "主机确认仅允许单独进行。")
        options = ["ClearAllForwardings=yes", "ForwardAgent=no", "ForwardX11=no",
                   "ConnectTimeout=15", "ConnectionAttempts=1", "PermitLocalCommand=no",
                   "IdentitiesOnly=yes", "UpdateHostKeys=no", "PreferredAuthentications=publickey",
                   "PasswordAuthentication=no", "KbdInteractiveAuthentication=no",
                   "ServerAliveInterval=30", "ServerAliveCountMax=3",
                   "StrictHostKeyChecking=" + ("ask" if trust else "yes"),
                   "BatchMode=" + ("no" if trust else "yes")]
        argv = [str(self.ssh), "-F", "none", "-t" if console else "-T"]
        for value in options:
            argv += ["-o", value]
        if self.key:
            argv += ["-i", str(self.key)]
        return argv + ["-p", str(self.port), self.server, command]

    def call(self, command, *, data=None, timeout=60, console=False, trust=False):
        require(not console or data is None, "ssh", "私人窗口不能接收自动输入。")
        args = self.args(command, console=console, trust=trust)
        options = (dict(creationflags=subprocess.CREATE_NEW_CONSOLE) if console else
                   dict(input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW))
        if console:
            # A launcher with redirected stdio must not pass its handles to the QR console.
            options["close_fds"] = True
        if not console and data is None:
            options["stdin"] = subprocess.DEVNULL
        env = {k: v for k, v in runtime_env().items()
               if not k.upper().startswith(("SSH_", "GIT_", "DISPLAY", "TERM", "BASH_ENV"))}
        try:
            result = subprocess.run(args, timeout=timeout, env=env, cwd=self.ssh.parent, **options)
        except (OSError, subprocess.TimeoutExpired):
            raise Stop("ssh", "SSH 中断，远端状态待核实。请先只读复查。", 4) from None
        return result.returncode, result.stdout

    def check(self):
        code, raw = self.call('test -x /usr/bin/python3 || exit 71; '
                              'exec /usr/bin/python3 -I -B -X utf8 - --json',
                              data=read(HERE / "linux_setup.py").replace(b"\r\n", b"\n"), timeout=180)
        if code == 255:
            return "ssh", "host_or_key", ()
        if code == 71 and not raw:
            return "dependencies", "install_packages", ("python3",)
        return parse_status(code, raw)

    def stage(self):
        if self.tag is not None:
            return
        data = remote_loader.packet(files())
        tag = hashlib.sha256(data).hexdigest()
        code, raw = self.call(loader("stage", tag), data=data)
        require(code == 0 and raw.strip() == b"verified", "remote_source",
                "远端安装文件校验失败，已保留旧桥。")
        self.tag = tag

    def apply(self, *, private=False):
        self.stage()
        code, raw = self.call(loader("private" if private else "apply", self.tag),
                              timeout=None if private else 3000, console=private)
        if private:
            # No QR code, terminal input, session, or login output comes back here.
            return self.check()
        return parse_status(code, raw)

    def route(self):
        code, data = self.call(loader("route"))
        try:
            require(code == 0 and len(data) == 36, "route", "未取得有效的本人投递目标。")
            sid = uuid.UUID(data.decode("ascii"))
            require(sid.version == 4 and str(sid).encode("ascii") == data, "route",
                    "收件目标格式不符合当前绑定要求。")
            return data
        except (ValueError, UnicodeError):
            raise Stop("route", "收件目标未通过核验。", 4) from None
