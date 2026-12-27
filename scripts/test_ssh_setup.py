"""Offline SSH contract checks. No SSH, package installation, credentials or services."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
import uuid


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import linux_setup as linux
import remote_loader as loader
import ssh_setup as ssh
import transfer


SID = str(uuid.UUID(int=1234, version=4))
TEST_SERVER = "owner@reserved.invalid"
PAIR = {"identity.json": b'{"test":1}\r\n', "pairing.json": b'{"test":2}\n',
        "sdk_token": b"synthetic-placeholder-only\n"}


def status(stage, reason, code=2, **kwargs):
    rc, obj = linux.result(stage, reason, code, **kwargs)
    return rc, json.dumps(obj).encode() + b"\n"


class Contract(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.mock = stack.enter_context
        if os.name == "posix":
            stack.callback(os.umask, os.umask(0o077))
        folder = self.mock(tempfile.TemporaryDirectory(dir=HERE))
        self.home = Path(folder) / "fixture"
        self.home.mkdir(mode=0o700)
        self.client = Path(folder) / "example"
        self.client.mkdir(mode=0o700)
        for name, value in PAIR.items():
            (self.client / name).write_bytes(value)
        self.mock(patch.object(Path, "home", return_value=self.home))
        self.mock(patch.object(subprocess, "Popen", side_effect=AssertionError("external process")))
        self.proc = self.mock(patch.object(subprocess, "run", side_effect=AssertionError("external process")))
        self.mock(patch.object(subprocess, "CREATE_NEW_CONSOLE", 16, create=True))
        self.mock(patch.object(subprocess, "CREATE_NO_WINDOW", 134217728, create=True))
        self.mock(patch.object(ssh, "runtime_env", return_value={
            "SSH_AUTH_SOCK": "unused", "git_dir": "unused", "TERM": "unused", "BASH_ENV": "unused",
            "DISPLAY": "unused", "PATH": "example"}))
        self.mock(patch.object(linux, "processes", return_value=set()))
        self.mock(patch.object(linux, "session_exists", return_value=False))
        self.mock(patch.object(linux, "lock_held", return_value=False))
        self.mock(patch.object(linux, "dependencies", return_value=[]))
        self.mock(patch.object(linux, "input_private", side_effect=AssertionError("private terminal")))
        # Emulate Linux ownership and permissions for the synthetic Windows test tree only.
        if os.name == "nt":
            # Emulate POSIX hard-link publication in restricted Windows environments.
            def publish_file(src, dst):
                with Path(dst).open("xb") as out:
                    out.write(Path(src).read_bytes())
            self.mock(patch.object(os, "link", side_effect=publish_file))
            original = Path.stat
            def fake_stat(p, **kwargs):
                info = original(p, **kwargs)
                if p != self.home and self.home not in p.parents:
                    return info
                values = list(info)
                values[4] = 123
                values[0] = stat.S_IFMT(info.st_mode) | (0o700 if stat.S_ISDIR(info.st_mode) else 0o600)
                return os.stat_result(values)
            self.mock(patch.object(os, "geteuid", return_value=123, create=True))
            self.mock(patch.object(Path, "stat", fake_stat))
            self.mock(patch.object(Path, "lstat", lambda p: fake_stat(p, follow_symlinks=False)))
        binary = self.client / "OpenSSH/ssh.exe"
        binary.parent.mkdir()
        binary.write_bytes(b"never executed")
        self.mock(patch.object(ssh, "system_dir", return_value=self.client))
        self.remote = ssh.Remote(TEST_SERVER, 2222)

    def wire(self, *replies):
        self.proc.side_effect = [NS(returncode=rc, stdout=out) for rc, out in replies]

    def test_system_ssh_accepts_windows_component_links_only(self):
        path = self.client / "OpenSSH/ssh.exe"
        original = Path.lstat
        def linked(item):
            if item == path:
                return NS(st_mode=stat.S_IFREG, st_nlink=2, st_file_attributes=0)
            return original(item)
        with patch.object(Path, "lstat", linked):
            self.assertEqual(ssh.system_ssh(), path)
            with self.assertRaises(ssh.Stop):
                ssh.safe(path)

    def test_openssh_noninteractive_no_config_or_forwarding(self):
        self.wire(status("install", "apply_required"))
        self.assertEqual(self.remote.check(), ("install", "apply_required", ()))
        call = self.proc.call_args
        argv = call.args[0]
        self.assertEqual(argv[1:4], ["-F", "none", "-T"])
        self.assertEqual(argv[-4:-1], ["-p", "2222", TEST_SERVER])
        for field in ("ClearAllForwardings=yes", "ForwardAgent=no", "ForwardX11=no",
                      "PreferredAuthentications=publickey", "BatchMode=yes", "StrictHostKeyChecking=yes"):
            self.assertIn(field, argv)
        self.assertIn("-I -B -X utf8 - --json", argv[-1])
        self.assertNotIn("--apply", argv[-1])
        self.assertEqual(call.kwargs["input"], ssh.files()["linux_setup.py"].encode())
        self.assertEqual(call.kwargs["env"], {"PATH": "example"})
        self.assertEqual(call.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
        self.assertEqual(call.kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(call.kwargs["stderr"], subprocess.DEVNULL)
        self.assertNotIn("stdin", call.kwargs)

    def test_explicit_identity_stays_local(self):
        key = r"D:\Example Keys\fixture"
        with patch.object(ssh, "safe", return_value=True), patch.object(Path, "is_file", return_value=True), \
                patch.object(Path, "stat", return_value=NS(st_size=42)):
            remote = ssh.Remote(TEST_SERVER, key=key)
        argv = remote.args("exit 0")
        self.assertEqual(argv[argv.index("-i") + 1], key)
        self.assertNotIn(key, argv[-1])
        self.assertIn("IdentitiesOnly=yes", argv)

    def test_private_trust_only_for_separate_console(self):
        self.wire((0, None))
        self.remote.call("exit 0", console=True, trust=True, timeout=None)
        call = self.proc.call_args
        self.assertEqual(call.args[0][1:4], ["-F", "none", "-t"])
        self.assertIn("StrictHostKeyChecking=ask", call.args[0])
        self.assertIn("BatchMode=no", call.args[0])
        self.assertTrue({"stdin", "input", "stdout", "stderr"}.isdisjoint(call.kwargs))
        for kwargs in ({"console": True, "data": b"test"}, {"trust": True}, {"console": True, "trust": True}):
            with self.assertRaises(ssh.Stop):
                self.remote.call("other", **kwargs)
        self.assertEqual(self.proc.call_count, 1)

    def test_private_result_comes_only_from_fresh_check(self):
        self.wire((0, b"verified\n"), (1, b"private-output"), status("bind", "apply_required"))
        self.assertEqual(self.remote.apply(private=True), ("bind", "apply_required", ()))
        stage, private, after = self.proc.call_args_list
        self.assertEqual(stage.args[0][3], "-T")
        self.assertEqual(private.args[0][3], "-t")
        self.assertIn("StrictHostKeyChecking=yes", private.args[0])
        self.assertEqual(private.kwargs["creationflags"], subprocess.CREATE_NEW_CONSOLE)
        self.assertTrue({"stdin", "input", "stdout", "stderr"}.isdisjoint(private.kwargs))
        self.assertEqual(shlex.split(private.args[0][-1])[-2:], ["private", self.remote.tag])
        self.assertEqual(after.args[0][3], "-T")
        self.assertIn("--json", after.args[0][-1])

    def test_stage_once_then_apply_and_private(self):
        self.wire((0, b"verified\n"), status("bind", "private_terminal"),
                  (0, None), status("healthy", "connected", 0))
        self.assertEqual(self.remote.apply(), ("bind", "private_terminal", ()))
        self.assertEqual(self.remote.apply(private=True), ("healthy", "connected", ()))
        self.assertEqual(self.proc.call_count, 4)
        stage, apply = self.proc.call_args_list[:2]
        self.assertEqual(hashlib.sha256(stage.kwargs["input"]).hexdigest(), self.remote.tag)
        self.assertNotIn("\r", stage.args[0][-1])
        self.assertEqual(shlex.split(apply.args[0][-1])[-2:], ["apply", self.remote.tag])
        self.assertEqual(apply.kwargs["stdin"], subprocess.DEVNULL)
        self.assertIsNone(apply.kwargs["input"])

    def test_loader_shell_quoting_matches_source(self):
        code = ssh.read(ssh.HERE / "remote_loader.py").decode().replace("\r\n", "\n")
        for mode in ("stage", "apply", "private", "route"):
            tag = "a" * 64 if mode != "route" else ""
            args = shlex.split(ssh.loader(mode, tag))
            self.assertEqual(args[:7], ["exec", "/usr/bin/python3", "-I", "-B", "-X", "utf8", "-c"])
            self.assertEqual(args[7:], [code, mode] + ([tag] if tag else []))
            self.assertLess(len(subprocess.list2cmdline(self.remote.args(ssh.loader(mode, tag)))), 32767)

    def test_preflight_has_no_local_helpers(self):
        no_helpers = self.home / "not-staged"
        with patch.object(linux, "__file__", "<stdin>"):
            code, outcome = linux.Setup(self.home, scripts=no_helpers).deploy()
            self.assertEqual(ssh.parse_status(code, json.dumps(outcome).encode()), ("install", "apply_required", ()))
            with self.assertRaises((FileNotFoundError, linux.Blocked)):
                linux.Setup(self.home, apply=True, scripts=no_helpers).deploy()
        self.assertFalse(list(self.home.iterdir()))
        self.proc.assert_not_called()

    def test_exit_codes_and_missing_packages(self):
        self.wire((255, b"synthetic-banner"), (71, b""), status("dependencies", "install_packages", missing=["tmux"]))
        self.assertEqual(self.remote.check(), ("ssh", "host_or_key", ()))
        self.assertEqual(self.remote.check(), ("dependencies", "install_packages", ("python3",)))
        self.assertEqual(self.remote.check(), ("dependencies", "install_packages", ("tmux",)))
        self.assertTrue(ssh.apt_command(("tmux", "git")).endswith(" git tmux"))
        with self.assertRaises(ssh.Stop):
            ssh.apt_command(("unlisted",))

    def test_status_reasons_agree_without_counter_passthrough(self):
        for stage, reason, rc in (("transfer", "pairing_required", 2), ("install", "apply_required", 2),
                                  ("bind", "confirm_existing", 2), ("bind", "private_terminal", 2),
                                  ("start", "apply_required", 2), ("blocked", "first_chat_review", 1),
                                  ("blocked", "partial_binding", 1), ("blocked", "inspect_delivery", 1),
                                  ("healthy", "connected", 0)):
            packet = status(stage, reason, rc, counters={"outbound_queue": 7})
            self.assertEqual(ssh.parse_status(*packet), (stage, reason, ()))

    def test_incoherent_status_or_banner_stops_without_echo(self):
        for code, data in ((0, b"synthetic-banner\n{}"), (1, b"x" * 4097),
                           status("transfer", "apply_required"), status("healthy", "connected", 1),
                           status("blocked", "synthetic-banner", 1), status("healthy", "apply_required", 0),
                           status("dependencies", "install_packages", missing=["synthetic-banner"])):
            with self.assertRaises(ssh.Stop) as result:
                ssh.parse_status(code, data)
            self.assertEqual(result.exception.step, "remote_status")
            self.assertNotIn("synthetic-banner", result.exception.message)

    def test_timeout_stops_without_retry(self):
        self.proc.side_effect = subprocess.TimeoutExpired("private-output", 1)
        with self.assertRaises(ssh.Stop) as failure:
            self.remote.apply()
        self.assertEqual(self.proc.call_count, 1)
        self.assertNotIn("private-output", failure.exception.message)
        self.assertIsNone(self.remote.tag)

    def test_stage_unconfirmed_does_not_apply(self):
        self.wire((0, b"unverified\n"))
        with self.assertRaises(ssh.Stop):
            self.remote.apply()
        self.assertEqual(self.proc.call_count, 1)
        self.assertIsNone(self.remote.tag)

    def test_staging_packet_matches_real_helpers_and_can_resume(self):
        files = ssh.files()
        self.assertEqual(set(files), set(linux.HELPERS) | {"linux_setup.py"})
        raw = loader.packet(files)
        self.assertLess(len(raw), 512 * 1024)
        self.assertTrue(raw.isascii())
        tag = hashlib.sha256(raw).hexdigest()
        folder = self.home / ".wechat-muse-setup" / tag
        folder.mkdir(parents=True)
        existing = folder / "bridge_ctl.py"
        existing.write_bytes(files[existing.name].encode())
        stamp = existing.stat().st_mtime_ns
        for data in (raw, raw, None):
            entry = loader.bundle_home(self.home, tag, data)
            self.assertEqual(entry, folder / "linux_setup.py")
            for name in linux.HELPERS:
                self.assertEqual(linux.helper(folder / name, name), files[name].encode())
            self.assertEqual(existing.stat().st_mtime_ns, stamp)

    def test_incomplete_or_changed_file_preserved(self):
        packet = loader.packet(ssh.files())
        tag = hashlib.sha256(packet).hexdigest()
        entry = loader.bundle_home(self.home, tag, packet)
        entry.write_bytes(b"partial file")
        for data in (None, packet):
            with self.assertRaises(ValueError):
                loader.bundle_home(self.home, tag, data)
            self.assertEqual(entry.read_bytes(), b"partial file")

    def test_interrupted_staging_can_resume(self):
        packet = loader.packet(ssh.files())
        tag = hashlib.sha256(packet).hexdigest()
        with patch.object(os, "fsync", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                loader.bundle_home(self.home, tag, packet)
        self.assertEqual(list((self.home / ".wechat-muse-setup" / tag).iterdir()), [])
        entry = loader.bundle_home(self.home, tag, packet)
        self.assertEqual(entry.read_bytes(), ssh.files()["linux_setup.py"].encode())

    def test_invalid_packet_creates_no_directory(self):
        bad = json.dumps({"other": "unexpected"}).encode()
        for tag in ("0" * 64, hashlib.sha256(bad).hexdigest()):
            with self.assertRaises(ValueError):
                loader.bundle_home(self.home, tag, bad)
        self.assertEqual(list(self.home.iterdir()), [])

    def deliver(self, data):
        # Run only the fixed Python packet reader. No shell, SSH or real directory lock.
        tokens = shlex.split(transfer.remote)
        self.assertEqual(tokens[:-1], ["umask", "077", "exec", "/usr/bin/python3", "-I", "-B", "-c"])
        fake_lock = NS(LOCK_EX=2, LOCK_NB=4, flock=Mock())
        def open_home(path, flags):
            self.assertEqual(path, self.home)
            return -42
        def home_stat(fd):
            self.assertEqual(fd, -42)
            return self.home.stat()
        with patch.dict(sys.modules, {"fcntl": fake_lock}), patch.object(os, "open", open_home), \
             patch.object(os, "O_DIRECTORY", 0, create=True), patch.object(os, "O_NOFOLLOW", 0, create=True), \
             patch.object(os, "fstat", home_stat), patch.object(sys, "stdin", NS(buffer=io.BytesIO(data))), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            exec(compile(tokens[-1], "<offline transfer reader>", "exec"), {"__name__": "__main__"})
        fake_lock.flock.assert_called_once_with(-42, 6)
        return output.getvalue().encode()

    def test_transfer_matches_linux_inspection_and_never_overwrites(self):
        packet = transfer.payload(self.client)
        expected = b"".join(len(raw).to_bytes(4, "big") + hashlib.sha256(raw).digest() + raw
                            for raw in PAIR.values())
        self.assertEqual(packet, expected)
        self.assertEqual(self.deliver(packet), b"3/3 verified\n")
        self.assertEqual(linux.Setup(self.home).inspect_state(), "unbound")
        with self.assertRaises(FileExistsError):
            self.deliver(packet)
        folder = self.home / "wechat-state/muse"
        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, PAIR)

    def test_transfer_corrupt_truncated_or_extra_bytes_never_commit(self):
        data = transfer.payload(self.client)
        for packet in (data[:3], data[:-1], data + b"x", data[:-1] + b"!"):
            with self.assertRaises((SystemExit, ValueError)):
                self.deliver(packet)
            self.assertFalse((self.home / "wechat-state").exists())

    def test_transfer_only_over_binary_stdin(self):
        self.wire((0, b"3/3 verified\n"), (0, b"unconfirmed result"))
        transfer.send(self.client, self.remote)
        call = self.proc.call_args
        self.assertEqual(call.args[0][3], "-T")
        self.assertEqual(call.kwargs["input"], transfer.payload(self.client))
        self.assertEqual(call.args[0][-1], transfer.remote)
        self.assertNotIn("synthetic-placeholder-only", str(call.args[0]) + repr(call.kwargs["env"]))
        with self.assertRaises(ssh.Stop) as failure:
            transfer.send(self.client, self.remote)
        self.assertEqual(failure.exception.step, "transfer_review")
        self.assertEqual(self.proc.call_count, 2)

    def test_invalid_data_fails_before_any_transfer(self):
        for name in PAIR:
            with self.subTest(name=name):
                (self.client / name).write_bytes(b"invalid example")
                with self.assertRaises(ssh.Stop):
                    transfer.send(self.client, self.remote)
                (self.client / name).write_bytes(PAIR[name])
        self.proc.assert_not_called()

    def test_rejected_or_missing_source_stops_locally(self):
        (self.client / "sdk_token").unlink()
        with self.assertRaises(ssh.Stop):
            transfer.send(self.client, self.remote)
        (self.client / "sdk_token").write_bytes(PAIR["sdk_token"])
        (self.client / "rejected.json").write_bytes(b"{}")
        with self.assertRaises(ssh.Stop):
            transfer.send(self.client, self.remote)
        self.proc.assert_not_called()

    def configured(self):
        self.deliver(transfer.payload(self.client))
        setup = linux.Setup(self.home)
        wechat = setup.state / "wechat"
        wechat.mkdir()
        (wechat / "session.json").write_bytes(b'{"test":true}')
        settings = dict(MUSE_SESSION_ID=SID, **linux.ENV)
        setup.config.write_bytes("".join(f"{k}={v}\n" for k, v in settings.items()).encode())
        setup.owner.write_bytes(b"fixture-owner\n")
        return setup

    def test_route_uses_exact_approval_bytes_from_linux(self):
        s = self.configured()
        for ending in (b"\n", b"\r\n", b""):
            s.owner.write_bytes(b"fixture-owner" + ending)
            s.consent.write_bytes(s.approval())
            self.assertEqual(s.inspect_state(), "bound")
            private = loader.private_route(self.home)
            self.assertEqual(private, SID.encode("ascii"))
            self.wire((0, private))
            self.assertEqual(self.remote.route(), private)
            call = self.proc.call_args
            self.assertNotIn(SID, str(call.args[0]))
            self.assertEqual(call.kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(call.kwargs["stdout"], subprocess.PIPE)

    def test_legacy_binding_and_changed_owner(self):
        s = self.configured()
        self.assertEqual(s.inspect_state(), "bound")
        self.assertEqual(loader.private_route(self.home), SID.encode())
        s.consent.write_bytes(s.approval())
        s.owner.write_bytes(b"fixture-other\n")
        with self.assertRaises(linux.Blocked):
            s.inspect_state()
        with self.assertRaises(ValueError):
            loader.private_route(self.home)

    def test_changed_config_rejected_at_both_ends(self):
        s = self.configured()
        config = s.config.read_bytes()
        for data in (config + b"PUSH_PORT=0\n", config.replace(b"MCP_ENABLED=off", b"MCP_ENABLED=on")):
            s.config.write_bytes(data)
            with self.assertRaises(linux.Blocked):
                s.inspect_state()
            with self.assertRaises(ValueError):
                loader.private_route(self.home)

    def test_only_exact_binary_uuid4_accepted(self):
        for rc, value in ((0, SID.encode() + b"\n"), (0, b"x" * 36), (0, b"\xff" * 36),
                          (0, str(uuid.UUID(int=2, version=1)).encode()), (4, SID.encode())):
            self.wire((rc, value))
            with self.assertRaises(ssh.Stop) as error:
                self.remote.route()
            self.assertNotIn(SID, error.exception.message)

    def test_loader_dispatch_no_terminal_data_to_automation(self):
        raw = loader.packet(ssh.files())
        tag = hashlib.sha256(raw).hexdigest()
        entry = loader.bundle_home(self.home, tag, raw)
        with patch.object(sys, "platform", "linux"), patch.object(os, "execv") as execute, \
             patch.object(os, "umask"), patch.object(sys, "dont_write_bytecode", True), \
             patch.object(sys, "flags", NS(isolated=True, utf8_mode=1)):
            for mode, flag in (("apply", "--json"), ("private", "--interactive")):
                loader.main([mode, tag])
                execute.assert_called_once_with(sys.executable, [sys.executable, "-I", "-B", "-X", "utf8",
                                                               str(entry), "--apply", flag])
                execute.reset_mock()
            with patch.object(sys, "stdout", NS(isatty=lambda: True)), self.assertRaises(ValueError):
                loader.main(["route"])
            execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
