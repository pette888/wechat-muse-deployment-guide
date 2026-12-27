"""微信接入 Muse · Windows 一站部署，Linux 本机可单独管理收发桥。"""
import argparse
import contextlib
import json
import os
from pathlib import Path
import sys

SCRIPTS = Path(__file__).resolve().parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
CODES = {0: "ready", 2: "invalid", 3: "pending", 4: "blocked"}
INVALID = "请核对参数。默认只读，--interactive 需 --apply。不要把口令、令牌或会话号填在命令里。"


class Invalid(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's default diagnostic can echo a private value supplied in error.
        raise Invalid()


def parse(argv):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--apply", action="store_true", help="准备缺失软件并继续已获授权的部署")
    parser.add_argument("--interactive", action="store_true", help="由本人在本机独立窗口完成授权")
    parser.add_argument("--json", action="store_true", help="输出单行隐去私人信息的检查结果")
    parser.add_argument("--messaging-only", action="store_true", help="仅部署微信收发桥，跳过本机分析")
    parser.add_argument("--root", help="独立运行目录，默认优先使用 D 盘")
    parser.add_argument("--alpha-exe", help="已有 Alpha.exe 完整路径，通常可自动发现")
    parser.add_argument("--server", help="本人指定的 Linux 用户名@主机，推荐通过本机窗口选择")
    parser.add_argument("--port", type=int, help="SSH 端口，默认 22")
    parser.add_argument("--key", help="SSH 私钥的本机文件路径，推荐通过本机窗口选择")
    switches = [s for s in argv if s.startswith("--")]
    if (len(set(switches)) != len(switches) or any("=" in s for s in switches)
            or any(not s.strip() or '"' in s or not s.isprintable() for s in argv)):
        raise Invalid()
    args = parser.parse_args(argv)
    if (args.interactive and not args.apply or args.alpha_exe and args.messaging_only
            or (args.key or args.port is not None) and not args.server
            or args.port is not None and not 1 <= args.port <= 65535):
        raise Invalid()
    return args


def linux(args, checks, progress):
    """Use the same Linux setup engine locally. Interactive binding requires a private TTY."""
    if args.root or args.alpha_exe or args.server or args.interactive and args.json:
        raise Invalid()
    if args.interactive and not all(x and x.isatty() for x in (sys.stdin, sys.stdout, sys.stderr)):
        return 3, "terminal", "请在本人独立的 Linux 终端继续，不要录屏、重定向或共享终端。"
    import linux_setup as service
    progress("linux", "核对本用户的收发桥、配置与运行状态。")
    home = Path.home()
    previous = os.umask(0o077)
    try:
        with service.exclusive(home) if args.apply else contextlib.nullcontext():
            code, state = service.Setup(home, args.apply, args.interactive).deploy()
    except service.Blocked as exc:
        code, state = service.result("blocked", str(exc), 1)
    finally:
        os.umask(previous)
    from ssh_setup import parse_status
    stage, reason, missing = parse_status(code, json.dumps(state))
    checks["linux"] = stage == "healthy"
    if checks["linux"]:
        return 0, "bridge", "已核实本机 Linux 收发桥在线。本人微信实际收发仍需核对。"
    if stage == "blocked":
        return 4, "linux_" + reason, "已保留原状态。按 docs/linux-setup.md 核查，勿重复扫码或启动。"
    note = {"dependencies": "需要系统组件 " + "、".join(missing),
            "install": "使用 --apply 准备或继续安装。", "start": "已绑定，请先确认旧桥状态再继续。",
            "transfer": "在本人 Windows 桌面用统一入口继续配对和传输。",
            "bind": "首次绑定请在本人私人终端使用 --apply --interactive。"}
    return 3, "linux_" + stage, note[stage]


def windows(args, checks, progress):
    import deploy_windows as setup
    try:
        step, message = setup.run(args, checks, progress)
        return 0, step, message
    except (setup.Stop, setup.alpha.Stop, setup.npu.Stop) as exc:
        return exc.code, exc.step, exc.message


def dispatch(args, checks, progress):
    if not (sys.flags.isolated and sys.dont_write_bytecode and sys.flags.utf8_mode):
        return 2, "python", "请从 install.ps1 启动，或用 python -I -B -X utf8 deploy.py 执行。"
    if sys.platform == "win32":
        return windows(args, checks, progress)
    if sys.platform == "linux":
        return linux(args, checks, progress)
    return 3, "platform", "完整部署需要 Windows x64。Linux 仅支持收发桥。"


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    machine = "--json" in argv
    checks = {"python": True}
    last = "source"

    def progress(step, message):
        nonlocal last
        last = step
        if not machine:
            print(f"[{step}] {message}", flush=True)

    try:
        args = parse(argv)
        code, step, message = dispatch(args, checks, progress)
    except Invalid:
        code, step, message = 2, "arguments", INVALID
    except KeyboardInterrupt:
        code, step, message = 3, "interrupted", "已中断。先只读核实当前状态，已有文件保留。"
    except Exception:
        code, step, message = 4, last, "当前步骤未能核实。已隐去原始异常。请先只读检查，再按文档排查。"
    # The controller never forwards unchecked driver output, identifiers or paths.
    report = dict(status=CODES[code], step=step, message=message,
                  checks={k: v for k, v in checks.items() if type(v) is bool})
    if machine:
        print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    else:
        print(f"[{report['status']} · {step}] {message}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
