"""Read-only by default. Private binding is available only in a separate user TTY."""
import argparse
import contextlib
import getpass
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid
import warnings


REV = "03ea050124a2d686b6da4ce6134effa7f46b9518"
ORIGIN = "https://github.com/cdle/wechat-muse-bridge.git"
SCRIPTS = Path(__file__).resolve().parent
PREVIOUS_CTL = "f7f134193c8e54f2bd75e6f8d263e96a9dfd5205c47c1036c46f001643de8f64"
HELPERS = {
    "first_chat.py": "5a4b8bf3f9ae9d8f86aad7d404e886f90f59665e6951da79a7335a5b5c885632",
    "bridge_ctl.py": "c068b2cc256b9feca6aa5c26b0444a7cf8db5eba5da185635ab28bec4828442b",
    "reply_recovery.py": "0f39e73b6a87012d840d82a06eeb519b067119f6f5033d4e4c746e600086b0d7",
    "status.py": "b0f1832b9366007816c755ec30298b64e154766af7335b757f8360b76a57bfa1",
}
ENV = {"MUSE_BACKEND": "gadget", "DEVICE_TOOLS": "off", "MCP_ENABLED": "off",
       "BRIDGE_DEBUG": "0", "PUSH_PORT": "0"}
COUNTERS = ("queue_pending", "queue_ambiguous", "outbound_queue",
            "outbound_ambiguous", "outbound_in_flight")
TOOLS = "/usr/bin:/bin:/usr/local/bin"


class Blocked(Exception):
    """Only fixed public reason codes cross the output boundary."""


def check(value, reason):
    if not value:
        raise Blocked(reason)


def result(stage, reason, code=2, **stats):
    return code, dict(ok=code == 0, stage=stage, reason=reason, **stats)


def present(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def safe(path, directory=False, private=True):
    st = path.lstat()
    check(stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink == 1,
          "unsafe_path")
    if sys.platform == "linux":
        check(st.st_uid == os.geteuid() and not st.st_mode & (0o077 if private else 0o022),
              "unsafe_permissions")
    return path


def read(path, private=True):
    check(0 < safe(path, private=private).stat().st_size <= 1048576, "invalid_file")
    return path.read_bytes()


def create(path, data):
    # A killed write can leave an unused temp file, never a partially valid binding.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".setup-", delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        os.link(tmp.name, path)  # atomic no-replace
    finally:
        os.unlink(tmp.name)


def helper(path, name):
    data = read(path, private=False).replace(b"\r\n", b"\n")
    check(hashlib.sha256(data).hexdigest() == HELPERS[name], "helper_conflict")
    return data


def validate_config(data):
    lines = data.decode().splitlines()
    fields = dict(line.split("=", 1) for line in lines)
    check(len(lines) == len(fields) == 6, "unsafe_settings")
    sid = fields.pop("MUSE_SESSION_ID", "")
    check(fields == ENV and sid == str(uuid.UUID(sid)) and uuid.UUID(sid).int, "unsafe_settings")
    return sid


def input_private(prompt):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(prompt).strip()


def command(args, *, show=False, timeout=60, cwd=None, capture=False):
    # Never propagate SSH agent, proxy, custom pip/git variables or bridge overrides.
    env = dict(HOME=str(Path.home()), PATH=TOOLS, LANG="C.UTF-8", GIT_TERMINAL_PROMPT="0",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_OPTIONAL_LOCKS="0",
               PIP_CONFIG_FILE=os.devnull, PIP_NO_INPUT="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
    if show:
        env["TERM"] = "xterm-256color"
    proc = subprocess.run(list(map(str, args)), cwd=cwd, env=env, timeout=timeout,
                          stdin=None if show else subprocess.DEVNULL,
                          stdout=None if show else subprocess.PIPE if capture else subprocess.DEVNULL,
                          stderr=None if show else subprocess.DEVNULL)
    return proc.returncode, proc.stdout


def run(args, reason, **kwargs):
    code, body = command(args, **kwargs)
    check(code == 0, reason)
    return body


def dependencies():
    missing = [cmd for cmd in ("git", "tmux", "ffmpeg") if not shutil.which(cmd, path=TOOLS)]
    if not all(importlib.util.find_spec(m) for m in ("venv", "ensurepip")):
        missing.append("python3-venv")
    if shutil.which("dpkg-query", path=TOOLS):
        for package in ("libgomp1", "ca-certificates"):
            rc, out = command(["dpkg-query", "-W", "-f=${db:Status-Status}", package], capture=True)
            if rc or out != b"installed":
                missing.append(package)
    return missing


@contextlib.contextmanager
def exclusive(home):
    import fcntl
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Blocked("setup_busy") from None
        yield
    finally:
        os.close(fd)


def lock_held(path):
    if not present(path):
        return False
    import fcntl
    with safe(path).open("rb") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def processes():
    # Look only for bridge executables of this Unix user. No command lines are returned.
    found = set()
    for path in Path("/proc").iterdir():
        if not path.name.isdecimal() or int(path.name) == os.getpid():
            continue
        try:
            if path.stat().st_uid != os.geteuid():
                continue
            args = (path / "cmdline").read_bytes().split(b"\0")[:8]
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            raise Blocked("process_check_denied") from None
        if any(arg.rsplit(b"/", 1)[-1] in {b"bridge_ctl.py", b"wechat-muse-bridge",
                                          b"wechat_muse_bridge", b"wechat_muse_bridge.__main__"}
               for arg in args):
            found.add(int(path.name))
    return found


def session_exists():
    path = Path("/tmp") / ("tmux-" + str(os.geteuid())) / "default"
    if not present(path):
        return False
    st = path.lstat()
    check(stat.S_ISSOCK(st.st_mode) and st.st_uid == os.geteuid(), "tmux_unreachable")
    rc, out = command(["tmux", "-N", "list-sessions", "-F", "#{session_name}"], capture=True)
    if rc:
        # A stopped tmux server may leave its Unix socket behind. Never unlink it.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(1)
            try:
                probe.connect(str(path))
            except (ConnectionRefusedError, FileNotFoundError):
                return False
    check(rc == 0, "tmux_unreachable")
    return b"wechat-main" in out.splitlines()


def heartbeat(state, now):
    path = state / "heartbeat.json"
    if not present(path):
        return None
    h = json.loads(read(path))
    check(type(h) is dict and type(h.get("pid")) is int and h["pid"] > 0
          and type(h.get("timestamp")) in (int, float) and 0 < h["timestamp"] <= now + 5,
          "invalid_heartbeat")
    age = now - h["timestamp"]
    stats = {name: h.get(name) for name in COUNTERS}
    check(all(v is None or type(v) is int and 0 <= v < 10**9 for v in stats.values()),
          "invalid_counters")
    healthy = (age < 90 and h.get("ok") is True and h.get("wechat_logged_in") is True
               and h.get("muse_connected") is True and h.get("muse_backend") == "gadget"
               and not h.get("last_safe_error"))
    return h["pid"], age, healthy, stats


class Setup:
    def __init__(self, home, apply=False, interactive=False, scripts=SCRIPTS):
        self.home, self.apply, self.interactive = home, apply, interactive
        self.scripts = scripts
        self.root, self.state = home / "wechat-bridge", home / "wechat-state"
        self.repo, self.venv = self.root / "repo", self.root / ".venv"
        self.py = self.venv / "bin/python"
        self.ctl = self.state / "bridge_ctl.py"
        self.config = self.state / "bridge.env"
        self.owner = self.state / "owner.id"
        self.consent = self.state / ".linux-start-v1"
        self.first_chat = self.state / ".first-chat-v1"

    def created_session(self):
        value = read(self.first_chat).decode("ascii")
        check(value == str(uuid.UUID(value)) and uuid.UUID(value).version == 4, "first_chat_review")
        return value

    def previous_launcher(self):
        return present(self.ctl) and hashlib.sha256(read(self.ctl)).hexdigest() == PREVIOUS_CTL

    def prepare_recovery(self, helpers):
        # Add the module only after the first-chat check of the empty state directory.
        module = self.state / "reply_recovery.py"
        if not present(module):
            create(module, helpers[module.name])
        helper(module, module.name)
        if self.previous_launcher():
            old = self.state / ".bridge_ctl.before-recovery"
            if not present(old):
                create(old, read(self.ctl))
            check(hashlib.sha256(read(old)).hexdigest() == PREVIOUS_CTL, "helper_conflict")
            with tempfile.NamedTemporaryFile(dir=self.state, prefix=".upgrade-", delete=False) as temp:
                temp.write(helpers[self.ctl.name])
                temp.flush()
                os.fsync(temp.fileno())
            check(not self.running("bound") and self.previous_launcher(), "existing_or_starting")
            os.replace(temp.name, self.ctl)
        helper(self.ctl, self.ctl.name)

    def inspect_state(self):
        s = self.state
        if not present(s):
            return "empty"
        safe(s, True)
        muse, wechat = s / "muse", s / "wechat"
        check(present(muse), "partial_transfer")
        safe(muse, True)
        check(not present(muse / "rejected.json"), "rejected")
        for name in ("identity.json", "pairing.json", "sdk_token"):
            path = muse / name
            check(present(path), "partial_transfer")
            value = read(path)
            if name == "sdk_token":
                check(len(value.split()) == 1, "bad_pairing")
            else:
                item = json.loads(value)
                check(type(item) is dict and item, "bad_pairing")
        if present(wechat):
            safe(wechat, True)
            for path in wechat.iterdir():
                safe(path, directory=path.is_dir())
        for path in s.iterdir():
            if path.is_symlink():
                raise Blocked("unsafe_path")
        for name in HELPERS:
            if name == self.ctl.name and self.previous_launcher():
                continue
            if present(s / name):
                helper(safe(s / name), name)
        sid = validate_config(read(self.config)) if present(self.config) else None
        if present(self.first_chat):
            check(sid and sid == self.created_session(), "first_chat_review")
        login = wechat / "session.json"
        if present(login) or present(self.owner):
            check(present(login) and present(self.owner) and present(self.config), "partial_binding")
            item = json.loads(read(login))
            check(type(item) is dict and item, "bad_session")
            owner = read(self.owner).decode().strip()
            check(owner and "," not in owner and not any(c.isspace() for c in owner), "bad_owner")
            if present(self.consent):
                check(read(self.consent) == self.approval(), "changed_binding")
            return "bound"
        check(not any(present(s / name) for name in ("heartbeat.json", ".linux-start-v1"))
              and not (present(wechat) and any(wechat.iterdir())), "old_state")
        return "unbound"

    def running(self, binding):
        h = heartbeat(self.state, time.time())
        busy = lock_held(self.state / "bridge.lock")
        active = processes()
        tmux = session_exists()
        if not (busy or active or tmux or h and h[1] < 90):
            if h and any(h[3][k] for k in ("queue_ambiguous", "outbound_ambiguous", "outbound_in_flight")):
                raise Blocked("inspect_delivery")
            return None
        if not (binding == "bound" and busy and tmux and h and active == {h[0]} and h[2]):
            return result("blocked", "existing_or_starting", 1)
        if any(h[3][k] for k in ("queue_ambiguous", "outbound_ambiguous")):
            return result("blocked", "inspect_delivery", 1, counters=h[3])
        return result("healthy", "connected", 0, counters=h[3])

    def install(self):
        marker = self.root / ".linux-setup-v1"
        finished = self.root / ".linux-ready-v1"
        if not present(self.root):
            if not self.apply:
                return False
            self.root.mkdir(mode=0o700)
            create(marker, REV.encode())
        safe(self.root, True)
        managed, complete = present(marker), present(finished)
        check((not managed or read(marker) == REV.encode()) and
              (not complete or managed and read(finished) == REV.encode()), "existing_install")
        if not present(self.repo):
            check(managed and not complete and not present(self.venv), "existing_install")
            if not self.apply:
                return False
            checkout = Path(tempfile.mkdtemp(dir=self.root, prefix=".clone-"))
            run(["git", "clone", "--no-checkout", ORIGIN, checkout], "clone_failed", timeout=600)
            run(["git", "-C", checkout, "checkout", "--detach", REV], "checkout_failed")
            check(not present(self.repo), "existing_install")
            checkout.rename(self.repo)
        safe(self.repo, True)
        safe(self.repo / ".git", True)
        git = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-C", self.repo]
        check(run(git + ["rev-parse", "HEAD"], "git_failed", capture=True).strip() == REV.encode(),
              "different_revision")
        check(not run(git + ["status", "--porcelain", "--untracked-files=no"],
                      "git_failed", capture=True).strip(),
              "modified_checkout")
        if present(self.venv):
            safe(self.venv, True)
            for name in ("bin", "lib"):
                if present(self.venv / name):
                    safe(self.venv / name, True, private=False)
        if not managed or complete:
            check(self.py.is_file() and (self.venv / "pyvenv.cfg").is_file(), "existing_install")
        elif not self.apply:
            return False
        else:
            run([sys.executable, "-I", "-B", "-m", "venv", self.venv], "venv_failed", timeout=180)
            run([self.py, "-I", "-B", "-m", "pip", "install", "./repo"], "pip_failed",
                timeout=1800, cwd=self.root)
        if self.apply:
            self.verify_sources(git)
            run([self.py, "-I", "-B", "-m", "pip", "check"], "dependencies_broken", timeout=120)
            run([self.py, "-I", "-B", "-c",
                 "from importlib.metadata import version;import sys;"
                 "sys.exit(version('wechat-muse-bridge')!='0.5.1')"], "version_mismatch")
            run([self.venv / "bin/wechat-muse-bridge", "--help"], "bridge_unavailable", cwd=self.root)
            if managed and not complete:
                create(finished, REV.encode())
        return True

    def verify_sources(self, git):
        # Ignore build/ and egg-info generated by pip, but never import a substituted bridge.
        matches = [d / "wechat_muse_bridge" for d in (self.repo, self.repo / "src")
                   if (d / "wechat_muse_bridge").is_dir()]
        installed = list(self.venv.glob("lib/python*/site-packages/wechat_muse_bridge"))
        check(len(matches) == len(installed) == 1, "source_mismatch")
        src, dst = matches[0], installed[0]
        for directory in (src, dst):
            safe(directory, True, private=False)
        tracked = run(git + ["ls-files", "-z", "--", str(src.relative_to(self.repo))],
                      "git_failed", capture=True)
        expected = {Path(os.fsdecode(p)).relative_to(src.relative_to(self.repo))
                    for p in tracked.split(b"\0") if p.endswith(b".py")}
        check(expected and {p.relative_to(dst) for p in dst.rglob("*.py")} == expected,
              "source_mismatch")
        for rel in expected:
            check(safe(src / rel, private=False).read_bytes() == safe(dst / rel, private=False).read_bytes(),
                  "source_mismatch")

    def start(self):
        # The tmux server may already exist. Start the worker with a clean environment.
        run(["tmux", "-f", "/dev/null", "new-session", "-d", "-s", "wechat-main",
             "-c", self.state, "/usr/bin/env", "-i", "HOME=" + str(self.home), "PATH=" + TOOLS,
             "LANG=C.UTF-8", "/bin/sh", "-c",
             'umask 077; exec "$HOME/wechat-bridge/.venv/bin/python" -I -B '
             '"$HOME/wechat-state/bridge_ctl.py" run >/dev/null 2>&1'], "start_failed")
        for _ in range(12):
            time.sleep(3)
            current = self.running("bound")
            if current and current[1]["reason"] != "existing_or_starting":
                return current
        return result("blocked", "check_start", 1)

    def deploy(self):
        safe(self.home, True, private=False)
        binding = self.inspect_state()
        current = self.running(binding)
        if current:
            return current
        # The Windows preflight streams this one file over SSH without creating
        # a remote directory. Only a full, verified helper set can apply changes.
        helpers = {} if not self.apply and __file__ == "<stdin>" else {
            n: helper(self.scripts / n, n) for n in HELPERS}
        missing = dependencies()
        if missing:
            return result("dependencies", "install_packages", missing=missing)
        if not self.install():
            return result("install", "apply_required")
        if binding == "empty":
            # transfer.py must exclusively create the entire directory.
            return result("transfer", "pairing_required")
        if not self.apply:
            return result("start" if binding == "bound" else "bind", "apply_required")
        for name, data in helpers.items():
            if name != "reply_recovery.py" and not present(self.state / name):
                create(self.state / name, data)
        if binding == "unbound" and not self.interactive:
            return result("bind", "private_terminal")
        if not present(self.config):
            check(binding == "unbound" and self.interactive and self.apply, "changed_binding")
            choice = input_private("输入本人已有专用旁聊 UUID，或输入 NEW 新建旁聊（隐藏） ")
            if choice == "NEW":
                check(self.inspect_state() == "unbound" and not present(self.config), "changed_binding")
                check(not self.running(binding), "existing_or_starting")
                try:
                    code, _ = command([self.py, "-I", "-B", "-X", "utf8", self.state / "first_chat.py",
                                       "--new"], timeout=300, show=True)
                except (subprocess.TimeoutExpired, KeyboardInterrupt):
                    code = 1
                check(code == 0, "first_chat_review" if present(self.first_chat) else "first_chat_stopped")
                check(present(self.first_chat), "first_chat_review")
                sid = self.created_session()
            else:
                try:
                    sid = str(uuid.UUID(choice))
                except ValueError:
                    raise Blocked("bad_session") from None
                check(uuid.UUID(sid).version == 4, "bad_session")
            config = "".join(k + "=" + v + "\n" for k, v in dict(MUSE_SESSION_ID=sid, **ENV).items())
            validate_config(config.encode())
            create(self.config, config.encode())
            check(self.inspect_state() == "unbound", "changed_binding")
        if binding != "bound" or not present(self.consent):
            if not self.interactive:
                return result("bind", "confirm_existing")
            note = ("先在 Muse 核实新旁聊的初始化回复已结束。" if present(self.first_chat) else "")
            check(input_private(note + "确认仅本人使用该旁聊，所有旧桥已停，允许绑定或继续运行。输入 YES（隐藏） ")
                  == "YES", "not_confirmed")
        check(not self.running(binding), "existing_or_starting")
        run([self.py, "-I", "-B", self.ctl, "probe"], "probe_failed", timeout=80)
        if binding == "unbound":
            check(self.inspect_state() == "unbound", "changed_binding")
            run([self.py, "-I", "-B", self.ctl, "login"], "login_failed", timeout=540, show=True)
        check(self.inspect_state() == "bound", "partial_binding")
        if not present(self.consent):
            create(self.consent, self.approval())
        check(read(self.consent) == self.approval(), "changed_binding")
        check(not self.running("bound"), "existing_or_starting")
        self.prepare_recovery(helpers)
        return self.start()

    def approval(self):
        return hashlib.sha256(read(self.config) + b"\0" + read(self.owner)).digest()


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        raise Blocked("invalid_arguments")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = SafeParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--apply", action="store_true", help="prepare or resume an authorized deployment")
    parser.add_argument("--json", action="store_true", help="emit only the machine-readable status")
    parser.add_argument("--interactive", action="store_true", help="private SSH terminal only, with --apply")
    try:
        args = parser.parse_args(argv)
        check(sys.platform == "linux", "linux_only")
        check(not args.interactive or args.apply and not args.json and all(
            s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr)), "private_terminal_required")
        os.umask(0o077)
        home = Path.home()
        with exclusive(home) if args.apply else contextlib.nullcontext():
            code, outcome = Setup(home, args.apply, args.interactive).deploy()
    except Blocked as error:
        code, outcome = result("blocked", str(error), 1)
    except (Exception, KeyboardInterrupt):
        code, outcome = result("blocked", "interrupted_or_invalid", 1)
    print(json.dumps(outcome, ensure_ascii=True) if "--json" in argv else
          outcome["stage"] + " / " + outcome["reason"] + " " + " ".join(outcome.get("missing", [])))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
