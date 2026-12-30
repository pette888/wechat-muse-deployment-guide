"""Synthetic fixtures only. Never launches a process, contacts a service or reads a user state."""
import asyncio
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import uuid


ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("linux_setup", ROOT / "linux_setup.py")
ls = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ls)
spec = importlib.util.spec_from_file_location("first_chat", ROOT / "first_chat.py")
fc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fc)


class LinuxSetup(unittest.TestCase):
    def setUp(self):
        if os.name == "posix":
            self.addCleanup(os.umask, os.umask(0o077))
        tree = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(tree.cleanup)
        self.home = Path(tree.name) / "private home"
        self.home.mkdir()
        scripts = Path(tree.name) / "scripts"
        scripts.mkdir()
        files = {}
        for n in ls.HELPERS:
            data = (n + "\n").encode()
            (scripts / n).write_bytes(data.replace(b"\n", b"\r\n"))
            files[n] = hashlib.sha256(data).hexdigest()
        self.s = ls.Setup(self.home, scripts=scripts)
        self.state = self.s.state
        self.record = []
        self.failing = ""
        self.sid = str(uuid.uuid4())
        self.proc = set()
        self.mock(ls, "HELPERS", files)
        if os.name == "nt":
            # Windows sandbox forbids hard links. Preserve Linux no-replace semantics.
            def exclusive_copy(src, dst):
                with Path(dst).open("xb") as output:
                    output.write(Path(src).read_bytes())
            self.mock(ls.os, "link", side_effect=exclusive_copy)
        self.mock(ls, "dependencies", return_value=[])
        self.mock(ls, "command", side_effect=self.fake)
        self.mock(ls.time, "sleep")
        self.mock(ls.subprocess, "run", side_effect=AssertionError("external command"))
        self.mock(ls, "processes", side_effect=lambda: self.proc)
        self.busy = self.mock(ls, "lock_held", return_value=False)
        self.tmux = self.mock(ls, "session_exists", return_value=False)
        self.prompt = self.mock(ls, "input_private", side_effect=[self.sid, "YES"])

    def mock(self, parent, attr, *args, **kwargs):
        p = patch.object(parent, attr, *args, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def paired(self):
        muse = self.state / "muse"
        muse.mkdir(parents=True)
        for n in ("identity.json", "pairing.json"):
            (muse / n).write_text('{"sample":true}')
        (muse / "sdk_token").write_text("private-placeholder")

    def bind(self):
        (self.state / "wechat").mkdir()
        (self.state / "wechat/session.json").write_text('{"sample":true}')
        self.s.owner.write_text("synthetic-owner\n")

    def pulse(self, **values):
        h = dict(pid=123, timestamp=time.time(), ok=True, muse_connected=True, wechat_logged_in=True,
                 muse_backend="gadget", **dict.fromkeys(ls.COUNTERS, 0))
        h.update(values)
        (self.state / "heartbeat.json").write_text(json.dumps(h))

    def online(self):
        self.proc = {123}
        self.busy.return_value = self.tmux.return_value = True
        self.pulse()

    def fake(self, args, **kwargs):
        args = list(map(str, args))
        self.record.append(args)
        if self.failing and self.failing in args:
            return 2, b"private-placeholder"
        if "clone" in args:
            (Path(args[-1]) / ".git").mkdir()
            src = Path(args[-1]) / "src/wechat_muse_bridge"
            src.mkdir(parents=True)
            (src / "__init__.py").write_bytes(b"")
        elif "ls-files" in args:
            return 0, b"src/wechat_muse_bridge/__init__.py\x00"
        elif "rev-parse" in args:
            return 0, (ls.REV + "\n").encode()
        elif "venv" in args:
            self.s.py.parent.mkdir(parents=True, exist_ok=True)
            self.s.py.touch()
            (self.s.venv / "pyvenv.cfg").touch()
        elif "install" in args:
            package = self.s.venv / "lib/python3.12/site-packages/wechat_muse_bridge"
            package.mkdir(parents=True)
            (package / "__init__.py").write_bytes(b"")
        elif args[-1] == "login":
            self.assertTrue(kwargs.get("show"))
            self.bind()
        elif args[-1] == "--new":
            self.assertTrue(kwargs.get("show"))
            self.assertEqual(Path(args[-2]), self.state / "first_chat.py")
            self.assertFalse(self.s.config.exists())
            self.s.first_chat.write_bytes(self.sid.encode("ascii"))
        elif "new-session" in args:
            self.online()
        else:
            self.assertFalse(kwargs.get("show"))
        return 0, b""

    def stage(self, stage, code=2):
        actual, report = self.s.deploy()
        self.assertEqual((actual, report["stage"]), (code, stage), report)
        self.assertEqual(report["ok"], not code)
        for fragment in (self.sid, "private-placeholder", "synthetic-owner", str(self.home)):
            self.assertNotIn(fragment, json.dumps(report))
            self.assertNotIn(fragment, json.dumps(self.record) if fragment != str(self.home) else "")
        return report["reason"]

    def calls(self, word):
        return sum(word in args for args in self.record)

    def ready(self):
        self.s.apply = True
        self.paired()
        self.stage("bind")
        self.s.interactive = True
        self.stage("healthy", 0)

    def test_check_never_writes(self):
        self.stage("install")
        self.assertFalse(list(self.home.iterdir()))
        self.assertFalse(self.record)
        self.prompt.assert_not_called()

    def test_new_route_then_resume(self):
        self.prompt.side_effect = ["NEW", "YES"]
        self.ready()
        self.s.interactive = False
        self.stage("healthy", 0)
        self.assertEqual(ls.validate_config(self.s.config.read_bytes()), self.sid)
        self.assertEqual(self.s.created_session(), self.sid)
        self.assertEqual([self.calls(k) for k in ("--new", "probe", "login", "new-session")], [1]*4)

    def test_reject_non_v4_before_first_config(self):
        self.paired()
        self.s.apply = self.s.interactive = True
        for value in (str(uuid.UUID(int=123, version=1)), "invalid"):
            self.prompt.side_effect = [value]
            with self.assertRaisesRegex(ls.Blocked, "bad_session"):
                self.s.deploy()
            self.assertFalse(self.s.config.exists())
            self.assertFalse(self.calls("login"))

    def test_new_requires_tty_phase(self):
        self.paired()
        self.s.apply = True
        self.assertEqual(self.stage("bind"), "private_terminal")
        self.prompt.assert_not_called()
        self.assertFalse(self.s.config.exists())
        self.assertFalse(self.calls("--new"))

    def test_manual_uuid_never_launches_sender(self):
        self.ready()
        self.assertEqual(self.calls("--new"), 0)
        self.assertFalse(self.s.first_chat.exists())

    def test_unknown_blocks_all_replay(self):
        self.paired()
        self.s.apply = self.s.interactive = True
        self.prompt.side_effect = ["NEW"]
        def interrupted(args, **kwargs):
            if args[-1] == "--new":
                self.s.first_chat.write_bytes(self.sid.encode("ascii"))
                raise ls.subprocess.TimeoutExpired("synthetic", 1)
            return self.fake(args, **kwargs)
        ls.command.side_effect = interrupted
        for _ in range(2):
            with self.assertRaisesRegex(ls.Blocked, "first_chat_review"):
                self.s.deploy()
        self.assertEqual(self.prompt.call_count, 1)
        self.assertEqual(self.calls("probe") + self.calls("login"), 0)
        self.assertFalse(self.s.config.exists())

    def test_new_cancelled_or_refused_before_send(self):
        self.paired()
        self.s.apply = self.s.interactive = True
        self.prompt.side_effect = ["NEW"]
        self.failing = "--new"
        with self.assertRaisesRegex(ls.Blocked, "first_chat_stopped"):
            self.s.deploy()
        self.assertFalse(self.s.first_chat.exists() or self.s.config.exists())
        self.assertEqual(self.calls("login"), 0)

    def test_interruption_after_ack_before_binding_reuses_config(self):
        self.paired()
        self.s.apply = self.s.interactive = True
        self.prompt.side_effect = ["NEW", "NO"]
        with self.assertRaisesRegex(ls.Blocked, "not_confirmed"):
            self.s.deploy()
        self.assertEqual(self.calls("login"), 0)
        self.prompt.side_effect = ["YES"]
        self.stage("healthy", 0)
        self.assertEqual(self.calls("--new"), 1)

    def test_changed_route_does_not_resume(self):
        self.prompt.side_effect = ["NEW", "YES"]
        self.ready()
        self.s.first_chat.write_bytes(str(uuid.uuid4()).encode())
        with self.assertRaisesRegex(ls.Blocked, "first_chat_review"):
            self.s.deploy()
        self.assertEqual(self.calls("--new"), 1)

    def test_old_bridge_started_during_prompt(self):
        self.paired()
        self.s.apply = self.s.interactive = True
        def race(prompt):
            self.tmux.return_value = True
            return "NEW"
        self.prompt.side_effect = race
        with self.assertRaisesRegex(ls.Blocked, "existing_or_starting"):
            self.s.deploy()
        self.assertFalse(self.calls("--new"))

    def test_new_refuses_partial_login(self):
        self.paired()
        self.s.apply = self.s.interactive = True
        self.prompt.side_effect = ["NEW"]
        self.s.owner.write_text("synthetic-owner")
        with self.assertRaisesRegex(ls.Blocked, "partial_binding"):
            self.s.deploy()
        self.prompt.assert_not_called()

    def test_interrupted_install_resumes_without_reclone(self):
        self.s.apply = True
        self.failing = "install"
        with self.assertRaisesRegex(ls.Blocked, "pip_failed"):
            self.s.deploy()
        self.failing = ""
        self.stage("transfer")
        self.stage("transfer")
        self.assertFalse(self.state.exists())
        self.assertEqual((self.calls("clone"), self.calls("install")), (1, 2))

    def test_failed_clone_left_in_isolation(self):
        self.s.apply = True
        self.failing = "clone"
        with self.assertRaisesRegex(ls.Blocked, "clone_failed"):
            self.s.deploy()
        self.assertFalse(self.s.repo.exists())
        self.failing = ""
        self.stage("transfer")
        self.assertEqual(self.calls("clone"), 2)

    def test_install_transfer_bind_start_repeat(self):
        self.s.apply = True
        self.stage("transfer")
        self.assertFalse(self.state.exists())
        self.ready()
        self.s.interactive = False
        self.stage("healthy", 0)
        self.assertEqual([self.calls(k) for k in ("clone", "install", "login", "new-session")], [1]*4)
        self.assertLess(next(i for i, a in enumerate(self.record) if "probe" in a),
                        next(i for i, a in enumerate(self.record) if "login" in a))
        self.assertEqual(self.prompt.call_count, 2)

    def test_reuse_after_stop(self):
        self.ready()
        self.s.interactive = False
        self.pulse(timestamp=time.time()-120)
        self.busy.return_value = self.tmux.return_value = False
        self.proc.clear()
        self.stage("healthy", 0)
        self.assertEqual((self.calls("new-session"), self.calls("login")), (2, 1))

    def test_prior_launcher_upgrade_only_when_stopped(self):
        self.ready()
        old = b"known release"
        self.mock(ls, "PREVIOUS_CTL", hashlib.sha256(old).hexdigest())
        self.s.ctl.write_bytes(old)
        backup = self.state / ".bridge_ctl.before-recovery"
        self.s.interactive = False
        self.stage("healthy", 0)
        self.assertEqual(self.s.ctl.read_bytes(), old)
        self.assertFalse(backup.exists())
        self.pulse(timestamp=time.time()-120)
        self.busy.return_value = self.tmux.return_value = False
        self.proc.clear()
        self.s.apply = False
        self.stage("start")
        self.assertFalse(backup.exists())
        self.s.apply = True
        self.stage("healthy", 0)
        self.assertEqual(backup.read_bytes(), old)
        self.assertEqual(self.s.ctl.read_bytes(), b"bridge_ctl.py\n")
        self.assertEqual((self.state / "reply_recovery.py").read_bytes(), b"reply_recovery.py\n")
        self.assertEqual((self.calls("new-session"), self.calls("login")), (2, 1))

    def test_prior_session_without_owner_is_not_replaced(self):
        self.paired()
        self.bind()
        self.s.owner.unlink()
        self.s.apply = True
        with self.assertRaisesRegex(ls.Blocked, "partial_binding"):
            self.s.deploy()
        self.assertFalse(self.record)
        self.assertTrue((self.state / "wechat/session.json").exists())

    def test_missing_transfer_file(self):
        self.paired()
        (self.state / "muse/sdk_token").unlink()
        with self.assertRaisesRegex(ls.Blocked, "partial_transfer"):
            self.s.deploy()

    def test_rejected_identity(self):
        self.paired()
        (self.state / "muse/rejected.json").touch()
        with self.assertRaisesRegex(ls.Blocked, "rejected"):
            self.s.deploy()
        self.assertFalse(self.record)

    def test_existing_local_script_is_not_overwritten(self):
        self.paired()
        self.s.ctl.write_bytes(b"local edits")
        self.s.apply = True
        with self.assertRaisesRegex(ls.Blocked, "helper_conflict"):
            self.s.deploy()
        self.assertEqual(self.s.ctl.read_bytes(), b"local edits")

    def test_existing_install_conflict(self):
        self.s.root.mkdir()
        self.s.apply = True
        with self.assertRaisesRegex(ls.Blocked, "existing_install"):
            self.s.deploy()
        self.assertFalse(self.record)

    def test_changed_package_cannot_be_reused(self):
        self.s.apply = True
        self.stage("transfer")
        package = self.s.venv / "lib/python3.12/site-packages/wechat_muse_bridge"
        (package / "__init__.py").write_bytes(b"local change")
        with self.assertRaisesRegex(ls.Blocked, "source_mismatch"):
            self.s.deploy()
        self.assertEqual(self.calls("install"), 1)

    def test_legacy_owner_requires_private_confirm_only_once(self):
        self.paired()
        self.bind()
        fields = dict(MUSE_SESSION_ID=self.sid, **ls.ENV)
        self.s.config.write_bytes("".join(k+"="+v+"\n" for k, v in fields.items()).encode())
        self.s.apply = True
        self.assertEqual(self.stage("bind"), "confirm_existing")
        self.s.interactive = True
        self.prompt.side_effect = ["YES"]
        self.stage("healthy", 0)
        self.assertEqual(self.calls("login"), 0)
        self.assertEqual(self.prompt.call_count, 1)

    def test_mismatched_channel(self):
        self.ready()
        self.s.config.write_bytes(self.s.config.read_bytes().replace(b"DEVICE_TOOLS=off", b"DEVICE_TOOLS=on"))
        with self.assertRaisesRegex(ls.Blocked, "unsafe_settings"):
            self.s.deploy()
        self.assertEqual(self.calls("login"), 1)

    def test_another_tmux_or_process(self):
        self.s.apply = True
        self.tmux.return_value = True
        self.stage("blocked", 1)
        self.tmux.return_value = False
        self.proc = {123}
        self.stage("blocked", 1)
        self.proc.clear()
        self.busy.return_value = True
        self.stage("blocked", 1)
        self.assertFalse(self.record)

    def test_stale_or_missing_service(self):
        self.ready()
        self.pulse(timestamp=time.time()-100)
        self.stage("blocked", 1)
        self.pulse(muse_connected=False)
        self.stage("blocked", 1)
        self.pulse(pid=789)
        self.stage("blocked", 1)
        self.assertEqual(self.calls("new-session"), 1)

    def test_ambiguous_not_resent(self):
        self.ready()
        self.pulse(outbound_ambiguous=1)
        self.assertEqual(self.stage("blocked", 1), "inspect_delivery")
        self.proc.clear()
        self.tmux.return_value = self.busy.return_value = False
        self.pulse(timestamp=time.time()-100, outbound_in_flight=1)
        with self.assertRaisesRegex(ls.Blocked, "inspect_delivery"):
            self.s.deploy()
        self.assertEqual(self.calls("new-session"), 1)

    def test_probe_fails_before_qr(self):
        self.paired()
        self.s.apply = self.s.interactive = True
        self.failing = "probe"
        with self.assertRaisesRegex(ls.Blocked, "probe_failed"):
            self.s.deploy()
        self.assertEqual(self.calls("login"), 0)
        self.failing = ""
        self.prompt.side_effect = ["YES"]
        self.stage("healthy", 0)

    def test_interrupted_before_start_never_relogs(self):
        self.paired()
        self.s.apply = self.s.interactive = True
        self.failing = "new-session"
        with self.assertRaisesRegex(ls.Blocked, "start_failed"):
            self.s.deploy()
        self.failing = ""
        self.s.interactive = False
        self.stage("healthy", 0)
        self.assertEqual(self.calls("login"), 1)

    def test_missing_system_packages(self):
        ls.dependencies.return_value = ["tmux"]
        self.s.apply = True
        self.stage("dependencies")
        self.assertFalse(self.record)

    def test_interactive_cannot_mix_json(self):
        with patch.object(sys, "platform", "linux"), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(ls.main(["--apply", "--interactive", "--json"]), 1)
        self.assertEqual(json.loads(out.getvalue())["reason"], "private_terminal_required")
        self.assertFalse(self.record)

    def test_cli_error_does_not_echo_input(self):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(ls.main(["--json", "--session", self.sid]), 1)
        self.assertEqual(json.loads(out.getvalue())["reason"], "invalid_arguments")
        self.assertNotIn(self.sid, out.getvalue() + err.getvalue())

    def test_bound_identity_change_never_reports_healthy(self):
        self.ready()
        self.s.owner.write_bytes(b"other-owner\n")
        with self.assertRaisesRegex(ls.Blocked, "changed_binding"):
            self.s.deploy()
        self.assertEqual(self.calls("new-session"), 1)

    def test_errors_are_sanitized(self):
        with patch.object(sys, "platform", "linux"), patch.object(Path, "home", return_value=self.home), \
             patch.object(ls.Setup, "deploy", side_effect=ValueError(self.sid)), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(ls.main(["--json"]), 1)
        self.assertNotIn(self.sid, out.getvalue())
        self.assertEqual(json.loads(out.getvalue())["stage"], "blocked")

    def test_hard_link_refused(self):
        self.paired()
        if os.name == "nt":
            path = self.state / "muse/sdk_token"
            original = Path.lstat
            def lstat(p):
                st = original(p)
                if p != path:
                    return st
                fields = list(st)
                fields[3] = 2
                return os.stat_result(fields)
            self.mock(Path, "lstat", lstat)
        else:
            os.link(self.state / "muse/sdk_token", self.home / "other")
        with self.assertRaisesRegex(ls.Blocked, "unsafe_path"):
            self.s.deploy()


class FirstChat(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.mark = self.state / fc.MARK
        self.sent, self.lookups = [], []
        self.exists = [False, True]
        self.preferred_vm_id = "test-vm"
        self.vm = SimpleNamespace(vm_id=self.preferred_vm_id)
        self.vms = [self.vm]
        self.registered = asyncio.Event()
        self._register_device = False
        self.closed = self.stopped = False
        self.ack = lambda sid: {"message_id": "fake", "session_id": sid, "is_thread": True}
        self.guards = 0
        if os.name == "nt":
            # Windows does not expose POSIX directory fsync.
            def reserve(state, sid):
                with (state / fc.MARK).open("xb") as writer:
                    writer.write(sid.encode())
            p = patch.object(fc, "reserve", side_effect=reserve)
            p.start()
            self.addCleanup(p.stop)

    async def start(self):
        pass

    async def list_vms(self):
        return self.vms

    async def create_session(self, vm):
        self.assertIs(vm, self.vm)
        return SimpleNamespace(run=self.run_link, open_side_chat=self.open_side_chat,
                               send_chat=self.send_chat, _register_device=self._register_device,
                               registered=self.registered)

    async def run_link(self, stop):
        await stop.wait()
        self.stopped = True

    async def wait_session_ready(self, session):
        self.assertIs(session.registered, self.registered)

    async def close(self):
        self.closed = True

    async def open_side_chat(self, sid):
        self.lookups.append(sid)
        return SimpleNamespace(session_id=sid, exists=self.exists.pop(0))

    async def send_chat(self, message, *, session_id):
        self.assertEqual(self.mark.read_bytes(), session_id.encode())
        self.assertEqual(message, fc.MESSAGE)
        self.assertEqual(uuid.UUID(session_id).version, 4)
        self.sent.append(session_id)
        return dict(ok=True, status=200, response=self.ack(session_id))

    def guard(self):
        self.guards += 1
        if self.mark.exists():
            raise ValueError("already attempted")

    def initialize(self, guard=None):
        def select(vms, *, forced_vm_id):
            self.assertEqual(forced_vm_id, self.preferred_vm_id)
            return vms[0]
        asyncio.run(fc.initialize(self.state, self, select, lambda r: r["response"], guard or self.guard))

    def test_helper_matches_pinned_hash(self):
        for name in ls.HELPERS:
            ls.helper(ROOT / name, name)
        self.assertIn(ls.HELPERS["reply_recovery.py"], (ROOT / "bridge_ctl.py").read_text())

    def test_helper_refuses_nonterminal_or_wrong_entry(self):
        with patch.object(sys, "platform", "linux"), patch.object(sys, "argv", ["helper", "--new"]), \
             patch.object(sys, "stdin", io.StringIO("SEND\n")), patch.object(fc.getpass, "getpass") as ask, \
             patch.object(fc, "check_empty") as verify:
            with self.assertRaises(ValueError):
                fc.main()
            ask.assert_not_called()
            verify.assert_not_called()

    def test_empty_state_guard_rejects_every_existing_route(self):
        muse = self.state / "muse"
        muse.mkdir()
        for name in ("pairing.json", "identity.json", "sdk_token"):
            (muse / name).write_text("synthetic")
        wechat = self.state / "wechat"
        wechat.mkdir()
        original = Path.lstat
        def private_lstat(path):
            values = list(original(path))
            values[0] = stat.S_IFMT(values[0]) | 0o600
            values[4] = 123
            return os.stat_result(values)
        with patch.object(Path, "lstat", private_lstat), patch.object(os, "geteuid", return_value=123, create=True):
            fc.check_empty(self.state)
            for name in ("owner.id", "wechat/session.json", "bridge.env", "heartbeat.json", fc.MARK,
                         "muse/rejected.json", "muse/other"):
                candidate = self.state / name
                candidate.write_text("synthetic")
                with self.assertRaises(ValueError):
                    fc.check_empty(self.state)
                candidate.unlink()

    def test_fixed_text_new_only_and_exact_ack(self):
        self.initialize()
        self.assertTrue(self.closed and self.stopped)
        self.assertEqual(self.guards, 2)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.lookups, self.sent * 2)
        with self.assertRaises(ValueError):
            self.initialize()
        self.assertEqual(len(self.sent), 1)

    def test_enveloped_ack(self):
        original = self.ack
        self.ack = lambda sid: dict(result=original(sid))
        self.initialize()
        self.assertEqual(len(self.sent), 1)

    def test_existing_or_unverified_chat_never_sent(self):
        for exists in (True, None, 0):
            self.exists = [exists]
            with self.assertRaises(ValueError):
                self.initialize()
        self.assertFalse(self.mark.exists() or self.sent)

    def test_registered_device_refused(self):
        self._register_device = True
        with self.assertRaises(ValueError):
            self.initialize()
        self.assertFalse(self.sent or self.lookups)
        self.assertTrue(self.closed)

    def test_ambiguous_or_missing_preferred_vm(self):
        for preferred, vms in ((None, [self.vm]*2), ("absent", [self.vm]), ("test-vm", [self.vm]*2)):
            self.preferred_vm_id, self.vms = preferred, vms
            with self.assertRaises(ValueError):
                self.initialize()
        self.assertFalse(self.sent or self.lookups)

    def test_guard_rechecked_immediately_before_send(self):
        def guard():
            if self.lookups:
                raise ValueError("state changed")
        with self.assertRaises(ValueError):
            self.initialize(guard)
        self.assertFalse(self.mark.exists() or self.sent)

    def test_unknown_on_send_never_replayed(self):
        def timeout(sid):
            raise TimeoutError
        self.ack = timeout
        with self.assertRaises(TimeoutError):
            self.initialize()
        with self.assertRaises(ValueError):
            self.initialize()
        self.assertTrue(self.mark.is_file() and self.stopped and self.closed)
        self.assertEqual(len(self.sent), 1)

    def test_bad_or_ambiguous_ack_never_accepted(self):
        ok = self.ack("expected")
        for body in (None, {}, dict(ok, error="failed"), dict(ok, session_id="other"),
                     dict(ok, message_id=" "), dict(ok, is_thread=False),
                     dict(ok, messageId="other"), dict(ok, result=ok),
                     dict(result=ok, ok=False), dict(result=ok, status=409)):
            with self.assertRaises(ValueError):
                fc.verify_ack(dict(ok=True, status=200, response=body), "expected", lambda r: r["response"])

    def test_postcheck_failure_blocks_second_send(self):
        self.exists = [False, False]
        for _ in range(2):
            with self.assertRaises(ValueError):
                self.initialize()
        self.assertEqual(len(self.sent), 1)


if __name__ == "__main__":
    unittest.main()
