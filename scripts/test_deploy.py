"""New entry-point and resume scenarios. Everything external is replaced with synthetic state."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import deploy
import deploy_windows as flow
import owner_setup as owner
import linux_setup as linux
from windows_setup import Stop

REMOTE = "owner@fixture.invalid"
INFO = dict(server=REMOTE, port=22, key=None)
SID = str(uuid.UUID(int=100, version=4)).encode()
OTHER = str(uuid.UUID(int=101, version=4)).encode()
ONLINE = ("healthy", "connected", ())
MISSING = ("transfer", "pairing_required", ())
BIND = ("bind", "private_terminal", ())
FRESH = dict(task="absent", tray="absent", startup=False)
RUNNING = dict(task="running", tray="running", startup=True)
ON = ["--apply", "--interactive"]


class Controller(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.use = stack.enter_context
        self.use(patch.object(subprocess, "Popen", side_effect=AssertionError("no external processes")))
        self.use(patch.object(subprocess, "run", side_effect=AssertionError("no external processes")))
        self.root = Path(self.use(tempfile.TemporaryDirectory())) / "示例 目录"
        self.layout = flow.win.Layout(self.root, self.root / "Alpha.exe")
        self.checks = {}
        self.progress = Mock()
        self.mock(flow.ble, "validate_root", return_value=self.root)
        self.mock(flow.win, "environment", return_value=self.layout)
        self.inventory = self.mock(flow.win, "inventory", return_value=dict(FRESH))
        self.mock(flow.win, "installer_lock", side_effect=contextlib.nullcontext)
        self.hardware = self.mock(flow.win, "ps", return_value=b'{"radio":true}')
        self.mock(flow.alpha, "paths", return_value=(self.root, None))
        self.alpha = self.mock(flow.alpha, "prepare")
        self.mock(flow.alpha, "ready_exe", return_value=self.layout.alpha)
        self.win = self.mock(flow.win, "execute", side_effect=self.windows)
        self.ble = self.mock(flow.ble, "execute", side_effect=self.kit)
        self.remote = Mock(**INFO)
        self.remote.check.return_value = ONLINE
        self.remote.route.return_value = SID
        self.ssh = self.mock(flow.ssh, "Remote", return_value=self.remote)
        self.mock(flow.ssh, "system_ssh", return_value=self.root / "ssh.exe")
        self.payload = self.mock(flow.transfer, "payload", return_value=b"synthetic")
        self.send = self.mock(flow.transfer, "send_prepared")
        self.ui = Mock()
        self.ui.choose_server.return_value = INFO.copy()
        self.mock(owner, "Desktop", side_effect=self.desktop)
        self.mock(owner, "seal", side_effect=self.seal)
        self.mock(owner.ble, "secure", side_effect=self.secure)
        self.done = False

    def mock(self, obj, key, **options):
        return self.use(patch.object(obj, key, **options))

    def desktop(self, interactive):
        self.ui.interactive = interactive
        return self.ui

    def seal(self, raw, decrypt=False):
        if decrypt:
            self.assertTrue(raw.startswith(b"sealed"))
            return raw[6:][::-1]
        return b"sealed" + raw[::-1]

    def secure(self, path, create=False):
        if create:
            path.mkdir(parents=True)
        self.assertTrue(path.is_dir())

    def kit(self, root, apply, messaging, checks):
        self.assertEqual(root, self.root)
        checks["messaging"] = messaging
        checks["kit"] = True

    def windows(self, lay, apply, checks):
        checks["magpie"] = True
        if not apply and not self.done:
            checks.update(sdk=False, paired=False, task=False, tray=False, healthy=False)
            raise Stop("ble", "pending")
        if apply:
            self.assertEqual(owner.read_private(self.root, owner.HINT), SID)
            self.create_binding(SID)
            for marker in (lay.manifest, lay.exe, lay.home / "settings.bin", lay.release / "sdk-ok",
                           lay.private / "device.dpapi", lay.private / "policy.dpapi"):
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_bytes(b"fixture")
            self.inventory.return_value = RUNNING.copy()
            self.done = True
        checks.update(sdk=True, paired=True, task=True, tray=True, healthy=True, binding=True)

    def create_binding(self, sid):
        path = self.layout.private / "personal.dpapi"
        path.parent.mkdir(parents=True, exist_ok=True)
        record = dict(kind=path.name, value={"session": sid.decode()})
        flow.win.create(path, self.seal(json.dumps(record).encode()))

    def instance(self, *argv):
        return flow.Deployment(deploy.parse(["--root", str(self.root), *argv]), self.checks, self.progress)

    def result(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = deploy.main(["--json", *argv])
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        self.assertEqual(err.getvalue(), "")
        for private in (str(self.root), "private-example", REMOTE, SID.decode()):
            self.assertNotIn(private, out.getvalue())
        data = json.loads(out.getvalue())
        self.assertEqual(data["status"], deploy.CODES[rc])
        self.assertTrue(all(type(v) is bool for v in data["checks"].values()))
        return rc, data

    def test_invalid_arguments_never_echo(self):
        for flags in (["--magpie"], ["--token", "private-example"], ["--port", "21"], ["--interactive"], ["--apply"] * 2,
                      ["--messaging-only", "--alpha-exe", "private-example"], ["--server", REMOTE, "--port", "65536"],
                      ["--key", "private-example"], ["--server=private-example"], ["--ap"]):
            self.assertEqual(self.result(*flags)[0], 2)
        self.inventory.assert_not_called()

    def test_no_secret_or_progress_leaks(self):
        def fail(args, checks, progress):
            progress("inventory", "private-example")
            checks.update(private="private-example", online=False)
            raise ValueError("private-example")
        with patch.object(deploy, "dispatch", side_effect=fail):
            rc, response = self.result()
            self.assertEqual((rc, response["step"]), (4, "inventory"))
            self.assertNotIn("private", response["checks"])

    def test_default_only_checks(self):
        with self.assertRaises(Stop) as result:
            self.instance().run()
        self.assertEqual(result.exception.step, "ble")
        self.assertFalse(self.root.exists())
        self.ssh.assert_not_called()
        self.ui.choose_server.assert_not_called()
        self.ble.assert_not_called()
        self.assertFalse(self.alpha.call_args.args[2])

    def test_missing_alpha_and_provided_server_does_not_apply(self):
        self.alpha.side_effect = flow.alpha.Stop("prepare", "pending")
        with self.assertRaises(flow.alpha.Stop):
            self.instance("--server", REMOTE).run()
        self.assertTrue(self.checks["linux"])
        self.win.assert_not_called()
        self.remote.route.assert_not_called()
        self.remote.apply.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_existing_unmanaged_install_stops_before_writes(self):
        self.layout.release.mkdir(parents=True)
        with self.assertRaises(Stop) as stopped:
            self.instance(*ON).run()
        self.assertEqual((stopped.exception.step, stopped.exception.code), ("conflict", 4))
        self.assertFalse(list(self.layout.release.iterdir()))
        self.alpha.assert_not_called()
        self.ssh.assert_not_called()

    def test_pause_respected(self):
        self.inventory.return_value = dict(FRESH, task="disabled")
        with self.assertRaises(Stop) as stopped:
            self.instance(*ON).run()
        self.assertEqual(stopped.exception.step, "paused")
        self.ssh.assert_not_called()

    def test_existing_saved_host_must_match(self):
        owner.store_profile(self.root, INFO)
        for change in (["--server", "other@fixture.invalid"], ["--server", REMOTE, "--port", "2200"]):
            with self.assertRaises(Stop) as result:
                self.instance(*ON, "--messaging-only", *change).run()
            self.assertEqual(result.exception.step, "binding_changed")
        self.ssh.assert_not_called()
        self.assertEqual(owner.profile(self.root), INFO)

    def test_magpie_is_the_only_review_route(self):
        self.assertEqual(self.instance(*ON).run()[0], "services")
        self.assertTrue(self.checks["magpie"])
        self.assertTrue(self.checks["radio_detected"])
        self.ble.assert_called_once()

    def test_magpie_route_failure_stops_before_remote(self):
        self.win.side_effect = Stop("magpie", "missing")
        with self.assertRaises(Stop) as blocked:
            self.instance(*ON).run()
        self.assertEqual(blocked.exception.step, "magpie")
        self.ssh.assert_not_called()
        self.ble.assert_not_called()

    def test_no_radio_never_silently_downgrades(self):
        self.hardware.return_value = b'{"radio":false}'
        self.ui.offer_messaging.return_value = False
        for args in ([], ON):
            with self.assertRaises(Stop) as stopped:
                self.instance(*args).run()
            self.assertEqual(stopped.exception.step, "hardware")
        self.alpha.assert_not_called()
        self.ssh.assert_not_called()
        self.ble.assert_not_called()

    def test_approved_messaging_only_omits_hardware_and_alpha(self):
        self.assertEqual(self.instance("--messaging-only", *ON).run()[0], "bridge")
        self.inventory.assert_not_called()
        self.hardware.assert_not_called()
        self.alpha.assert_not_called()
        self.remote.route.assert_not_called()
        self.win.assert_not_called()
        self.assertEqual(owner.profile(self.root), INFO)
        self.assertEqual(self.instance("--messaging-only").run()[0], "bridge")
        self.ui.choose_server.assert_called_once()

    def test_unsupported_radio_offer_requires_private_approval(self):
        self.hardware.return_value = b'{"radio":false}'
        self.ui.offer_messaging.return_value = True
        self.assertEqual(self.instance(*ON).run()[0], "bridge")
        self.ui.offer_messaging.assert_called_once()
        self.win.assert_not_called()

    def test_noninteractive_never_asks_for_identity(self):
        self.remote.check.return_value = MISSING
        self.remote.apply.return_value = MISSING
        with self.assertRaises(Stop) as stopped:
            self.instance("--server", REMOTE, "--apply", "--messaging-only").run()
        self.assertEqual(stopped.exception.step, "linux_transfer")
        self.assertFalse(self.root.exists())
        self.ui.confirm.assert_not_called()
        self.ui.choose_server.assert_not_called()
        self.send.assert_not_called()

    def test_reuse_live_bridge_no_pair_on_rerun(self):
        self.assertEqual(self.instance(*ON).run()[0], "services")
        self.remote.apply.assert_not_called()
        self.ui.show_tasks.assert_called_once()
        self.assertTrue(all(self.checks[k] for k in ("windows", "linux", "managed", "binding", "sdk", "route_match",
                                                      "running", "paired", "task", "tray", "templates")))
        self.assertEqual(self.instance().run()[0], "services")
        self.assertEqual(self.instance(*ON).run()[0], "services")
        self.assertTrue(self.checks["magpie"])
        self.ble.assert_called_once()
        self.assertEqual(sum(bool(c.args[1]) for c in self.win.call_args_list), 1)
        self.ui.choose_server.assert_called_once()
        self.send.assert_not_called()

    def test_template_paths_and_no_clobber(self):
        owner.write_templates(self.layout)
        tasks = self.root / owner.FOLDER / "tasks"
        self.assertEqual(len(list(tasks.iterdir())), 2)
        for name in ("muse-alerts.txt", "muse-daily.txt"):
            value = (tasks / name).read_text(encoding="utf-8")
            self.assertEqual(value.count(str(self.root)), 1)
            self.assertNotIn(flow.win.TEMPLATE, value)
        path = tasks / "muse-daily.txt"
        path.write_bytes(b"custom")
        with self.assertRaises(Stop):
            owner.write_templates(self.layout)
        self.assertEqual(path.read_bytes(), b"custom")

    def test_new_schedule_and_previous_generated_draft(self):
        owner.write_templates(self.layout)
        tasks = self.root / owner.FOLDER / "tasks"
        path = tasks / "muse-alerts.txt"
        body = path.read_bytes()
        self.assertIn("每 90 分钟".encode(), body)
        self.assertIn("保留原频率".encode(), body)
        self.assertIn(b"21:00", (tasks / "muse-daily.txt").read_bytes())
        old = body.replace("每 90 分钟".encode(), "每 10 分钟".encode(), 1)
        path.write_bytes(old)
        owner.write_templates(self.layout)
        self.assertEqual(path.read_bytes(), old)
        custom = old + b"local edit"
        path.write_bytes(custom)
        with self.assertRaises(Stop):
            owner.write_templates(self.layout)
        self.assertEqual(path.read_bytes(), custom)

    def test_daily_owner_memory_is_optional_and_never_rewrites_a_draft(self):
        owner.write_templates(self.layout)
        path = self.root / owner.FOLDER / "tasks" / "muse-daily.txt"
        new = path.read_bytes()
        self.assertIn("明确授权".encode(),new)
        self.assertIn(b"direction=self",new)
        self.assertIn(b"memoryUse=verify_self",new)
        old,marker,_ = new.partition("\n6. 本人记忆".encode())
        self.assertTrue(marker)
        old += b"\n"
        path.write_bytes(old)
        owner.write_templates(self.layout)
        self.assertEqual(path.read_bytes(),old)
        edited = old + b"owner decision"
        path.write_bytes(edited)
        with self.assertRaises(Stop):
            owner.write_templates(self.layout)
        self.assertEqual(path.read_bytes(),edited)

    def test_cancel_does_not_store_target(self):
        self.ui.confirm.side_effect = Stop("profile", "cancel")
        with self.assertRaises(Stop):
            self.instance(*ON).run()
        self.assertFalse(self.root.exists())
        self.send.assert_not_called()
        self.ble.assert_not_called()

    def test_no_route_replacement(self):
        self.create_binding(OTHER)
        with self.assertRaises(Stop) as stopped:
            owner.match_route(self.layout, SID, True)
        self.assertEqual(stopped.exception.step, "binding_changed")
        owner.match_route(self.layout, OTHER, False)
        self.assertIsNone(owner.read_private(self.root, owner.HINT))

    def test_route_changed_after_binding_not_ready(self):
        self.remote.route.side_effect = [SID, OTHER]
        with self.assertRaises(Stop) as stopped:
            self.instance(*ON).run()
        self.assertEqual(stopped.exception.step, "remote_changed")
        self.ui.show_tasks.assert_not_called()
        owner.match_route(self.layout, SID, False)

    def test_ambiguous_migration_never_replayed(self):
        self.remote.check.return_value = MISSING
        self.remote.apply.return_value = MISSING
        self.mock(flow.ble, "messaging_state", return_value="ready")
        self.send.side_effect = Stop("transfer_review", "unconfirmed", 4)
        for _ in range(2):
            with self.assertRaises(Stop) as stopped:
                self.instance(*ON, "--messaging-only").run()
            self.assertEqual(stopped.exception.step, "transfer_review")
        self.send.assert_called_once()
        self.assertEqual(owner.read_private(self.root, owner.TRANSFER), b"reserved-v1")

    def test_bad_local_pairing_can_be_reselected(self):
        self.remote.check.return_value = MISSING
        self.remote.apply.return_value = MISSING
        self.mock(flow.ble, "messaging_state", return_value="ready")
        self.payload.side_effect = Stop("pairing", "invalid", 3)
        with self.assertRaises(Stop) as stopped:
            self.instance(*ON, "--messaging-only").run()
        self.assertEqual(stopped.exception.step, "pairing")
        self.assertIsNone(owner.read_private(self.root, owner.TRANSFER))
        self.send.assert_not_called()

    def test_only_missing_startup_can_be_completed_without_pairing(self):
        instance = self.instance(*ON)
        instance.active = True
        instance.lay = self.layout
        def check(lay, apply, state):
            state.update(task=True, tray=True, binding=True, startup=apply, healthy=apply)
            if not apply:
                raise Stop("health", "startup missing")
        self.win.side_effect = check
        instance.local()
        self.ble.assert_not_called()
        self.assertTrue(self.checks["startup"])
        self.assertEqual([c.args[1] for c in self.win.call_args_list], [False, True])

    def test_fresh_through_install_and_bind(self):
        self.remote.check.side_effect = [("install", "apply_required", ()), MISSING, ONLINE]
        self.remote.apply.side_effect = [MISSING, BIND, ONLINE]
        self.mock(flow.ble, "messaging_state", return_value="ready")
        self.assertEqual(self.instance(*ON).run()[0], "services")
        self.send.assert_called_once()
        self.assertEqual(self.remote.apply.call_count, 3)
        self.remote.apply.assert_called_with(private=True)
        self.assertEqual(self.remote.route.call_count, 2)

    def test_dependency_install_stops_on_repeat(self):
        self.remote.check.return_value = ("dependencies", "install_packages", ("tmux",))
        self.remote.call.return_value = (0, None)
        with self.assertRaises(Stop) as stopped:
            self.instance(*ON, "--messaging-only").run()
        self.assertEqual(stopped.exception.step, "packages")
        self.remote.call.assert_called_once()
        self.assertTrue(self.remote.call.call_args.kwargs["console"])

    def test_route_disappears_before_pairing(self):
        def changed(lay, apply, checks):
            if self.win.call_count > 1:
                raise Stop("magpie", "disconnected")
            self.windows(lay,apply,checks)
        self.win.side_effect = changed
        with self.assertRaises(Stop) as stopped:
            self.instance(*ON).run()
        self.assertEqual(stopped.exception.step,"magpie")
        self.send.assert_not_called()
        self.ble.assert_not_called()
        self.assertFalse(self.done)

    def test_noninteractive_preparation_never_opens_window(self):
        with self.assertRaises(Stop) as stopped:
            self.instance("--apply", "--server", REMOTE).run()
        self.assertEqual(stopped.exception.step, "owner")
        self.ui.confirm.assert_not_called()
        self.ui.show_tasks.assert_not_called()
        self.assertIsNone(owner.read_private(self.root, owner.HINT))
        self.assertFalse(self.done)

    def test_main_reports_safe_pending_and_cleanup(self):
        with patch.object(sys, "platform", "win32"):
            rc, response = self.result("--root", str(self.root), "--messaging-only")
        self.assertEqual((rc, response["step"]), (3, "server"))
        self.ui.close.assert_called_once()

    def test_linux_delegates_and_preserves_own_result_codes(self):
        with patch.object(sys, "platform", "linux"), patch.object(linux.Setup, "deploy") as run:
            run.return_value = linux.result("healthy", "connected", 0)
            self.assertEqual(self.result()[0], 0)
            run.return_value = linux.result("dependencies", "install_packages", missing=["tmux"])
            self.assertEqual(self.result()[0], 3)
            run.side_effect = linux.Blocked("partial_transfer")
            self.assertEqual(self.result()[0], 4)
            self.assertEqual(self.result("--apply", "--interactive")[0], 2)
            self.assertEqual(run.call_count, 3)


if __name__ == "__main__":
    unittest.main()
