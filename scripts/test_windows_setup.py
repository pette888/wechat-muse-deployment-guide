"""Isolated, synthetic checks for the Windows setup. Never opens real installation paths."""
import contextlib
import hashlib
import io
import json
from pathlib import Path, PureWindowsPath
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
import uuid
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import windows_setup as win


SID = str(uuid.UUID(int=1, version=4))
OTHER = str(uuid.UUID(int=2, version=4))
NO_TASK = dict(task="absent", tray="absent", startup=False)
ACTIVE = dict(task="running", tray="running", startup=True)
FIXTURE = b"fixture"
NOW = 1000


def run_inline(coro):
    # A real Windows asyncio loop opens a loopback socket pair at startup.
    # These mocked branches complete synchronously without any I/O.
    try:
        coro.send(None)
    except StopIteration as done:
        return done.value
    finally:
        coro.close()
    raise AssertionError("unexpected asynchronous operation")


def fake_files(lay):
    return {"live.py": FIXTURE}, b"owned"


def write(p, content=FIXTURE):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)


def fake_app(lay, files):
    for name, data in files.items():
        write(lay.app / name, data)
    write(lay.exe)
    write(lay.app / "tray.sha256", win.digest(FIXTURE).encode())


def mock_existing(lay):
    files, marker = fake_files(lay)
    write(lay.manifest, marker)
    fake_app(lay, files)
    for path in [lay.release / "sdk-ok", lay.home / "settings.bin",
                 *(lay.private / (name + ".dpapi") for name in ("device", "policy", "personal"))]:
        write(path)


class Case(unittest.TestCase):
    def setUp(self):
        self.resources = contextlib.ExitStack()
        self.addCleanup(self.resources.close)
        tmp = self.resources.enter_context(tempfile.TemporaryDirectory())
        self.lay = win.Layout(Path(tmp) / "isolated", Path(tmp) / "alpha.exe")
        write(self.lay.alpha)
        for obj, attr in [(win, "ps"), (win, "command"), (win.subprocess, "Popen"),
                          (win.urllib.request, "urlopen"), (win, "startup")]:
            self.resources.enter_context(patch.object(obj, attr, side_effect=AssertionError(attr)))

    def mock(self, name, **kwargs):
        return self.resources.enter_context(patch.object(win, name, **kwargs))

    def test_paths(self):
        self.assertEqual(win.windows_path("E:/本机 助手"), PureWindowsPath("E:/本机 助手"))
        self.assertEqual(win.windows_path("E:/工具/Alpha.exe", alpha=True).name, "Alpha.exe")
        for name in ["E:/", "E:/../a", "E:/a/../b", "//machine/share/a", "x", "C:folder",
                     "E:/a:b", "E:/a'bb", 'E:/a"bb', "E:/nul", "E:/name.", "E:/a|b", "E:/x%app%"]:
            with self.subTest(name=name), self.assertRaises(win.Stop):
                win.windows_path(name)
        with self.assertRaises(win.Stop):
            win.windows_path("E:/different.exe", alpha=True)

    def test_no_clobber(self):
        p = self.lay.alpha
        with self.assertRaises(win.Stop):
            win.create(p, b"second")
        self.assertEqual(p.read_bytes(), FIXTURE)
        win.create(p.with_suffix(".test"), b"one")
        self.assertEqual(p.with_suffix(".test").read_bytes(), b"one")

    def test_hardlink(self):
        p = self.lay.alpha
        info = NS(st_mode=p.stat().st_mode, st_nlink=2)
        with patch.object(Path, "lstat", return_value=info), self.assertRaises(win.Stop):
            win.present(p)

    def test_standalone_magpie_preflight(self):
        lay = win.Layout(PureWindowsPath("E:/work"), PureWindowsPath("E:/apps/Alpha.exe"))
        with (patch.object(win, "environment", return_value=lay), patch.object(win, "execute") as run,
              contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(win.main(["--root", "E:/work", "--json"]), 0)
            self.assertIs(run.call_args.args[0], lay)
            self.assertFalse(run.call_args.args[1])

    def test_render(self):
        lay = win.Layout(PureWindowsPath("E:/中文 助手"), PureWindowsPath("E:/应用/Alpha.exe"))
        src = (r'ROOT = r"D:\MuseBridge\temp"' + "\n" + r'PRIVATE = r"D:\MuseBridge\private"' +
               "\n" + r'ALPHA = r"d:\alpha\alpha.exe"').encode()
        result = win.render("live.py", src, lay).decode()
        self.assertIn(str(lay.alpha).lower(), result)
        self.assertIn(str(lay.root), result)
        self.assertNotIn(win.TEMPLATE, result)
        tray = (r'D:\MuseBridge D:\MuseBridge static readonly string Python=Path.Combine("a", "b");'
                r' extra.Text="检查 D:\\Alpha\\Alpha.exe";')
        rendered = win.render("Tray.cs", tray.encode(), lay).decode()
        self.assertIn(str(lay.py), rendered)
        self.assertIn(r"E:\\应用\\Alpha.exe", rendered)
        self.assertNotIn(r"D:\\Alpha\\Alpha.exe", rendered)
        self.assertIn(str(lay.alpha), win.render("V13.md", win.ALPHA_EXE.encode(), lay).decode())
        with self.assertRaises(win.Stop):
            win.render("live.py", b"pass", lay)
        self.assertTrue(win.render("v13_service.ps1", win.TEMPLATE.encode(), lay).startswith(b"\xef\xbb\xbf"))

    def test_sdk_archive_pin_and_traversal(self):
        def make(name, data=b"test\r\n"):
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as f:
                f.writestr(f"muse-gadget-sdk-{win.SDK_REV}/linux/src/musegadget/{name}", data)
            return out.getvalue()
        expected = {"__init__.py": b"test\n"}
        self.mock("SDK_HASH", new=win.tree_hash(expected))
        self.assertEqual(win.sdk_sources(make("__init__.py")), expected)
        for blob in [make("__init__.py", b"other"), make("../escape.py"), make("not_sdk.py")]:
            with self.assertRaises(win.Stop):
                win.sdk_sources(blob)

    def test_no_personal_args_or_logs(self):
        self.mock("environment", side_effect=ValueError("private-fixture"))
        for argv, code in [(["--root", "E:/ok", "--session", "private-fixture"], 2),
                           (["--root", "E:/ok"], 4), (["--root", "E:/ok", "--ap"], 2)]:
            captured = io.StringIO()
            with contextlib.redirect_stdout(captured):
                self.assertEqual(win.main(argv + ["--json"]), code)
            out = captured.getvalue()
            self.assertNotIn("private-fixture", out)
            self.assertEqual(set(json.loads(out)), {"step", "status", "message", "checks"})
            self.assertEqual(len(out.splitlines()), 1)

    def test_source_contract_if_integrated(self):
        # Also run from a complete checkout. No installed application is imported.
        if not win.SOURCE.is_dir():
            self.skipTest("standalone module before local-bridge integration")
        files, marker = win.sources(win.Layout(PureWindowsPath("E:/中文 部署"),
                                              PureWindowsPath("E:/alpha/Alpha.exe")))
        self.assertEqual(set(files), set(win.APP_FILES))
        self.assertNotIn(win.TEMPLATE.encode(), b"".join(files.values()))
        self.assertEqual(json.loads(marker)["source"], win.tree_hash(files))
        self.assertEqual(len(files), 43)
        self.assertIn("v14_magpie.py", files)
        self.assertIn(b"from v14_magpie import BridgeAgent", files["v14_pipeline.py"])
        self.assertIn("v14_privacy.py", files)
        self.assertIn("v14_mailbox.py", files)
        self.assertIn("v14_reconnect.py", files)
        self.assertTrue({"v14_guard.py", "v14_guard_rules.py", "v14_npu.py"}.isdisjoint(files))
        self.assertIn("v14_review_recovery.py", files)
        self.assertIn("手动切到 WinUSB", files["v6_pair.py"].decode())
        self.assertIn("6 分钟", files["v6_pair.py"].decode())
        self.assertNotIn("请稍等驱动切换提示", files["v6_pair.py"].decode())

    def test_build_inherits_private_acl_and_rechecks_before_pairing(self):
        lay = self.lay
        lay.private.mkdir(parents=True)
        system = lay.root / "System32"
        write(lay.root / "Microsoft.NET/Framework64/v4.0.30319/csc.exe")
        self.mock("system_dir", return_value=system)
        secure = self.mock("secure")
        def build(args, step, *, cwd, **kw):
            self.assertEqual(cwd.parent, lay.release)
            if step == "compile":
                write(cwd / "Liuli.exe")
        self.mock("command", side_effect=build)
        with patch.object(tempfile, "mkdtemp", side_effect=AssertionError("extra Windows ACE")):
            win.build_app(lay, fake_files(lay)[0])
        secure.assert_called_once_with(lay, False)
        self.assertTrue(lay.exe.is_file())
        self.assertFalse(list(lay.release.glob("build-*")))
        self.mock("command", side_effect=win.Stop("compile", "synthetic"))
        with self.assertRaises(win.Stop):
            win.build_app(lay, fake_files(lay)[0])
        self.assertFalse(list(lay.release.glob("build-*")))
        self.assertEqual(lay.exe.read_bytes(), FIXTURE)

    def test_task_script_process_policy(self):
        mock_existing(self.lay)
        self.mock("inventory", side_effect=[NO_TASK, NO_TASK, ACTIVE])
        self.mock("run_module", return_value=0)
        self.mock("startup", return_value=True)
        powershell = self.mock("ps")
        with patch.object(win.subprocess, "Popen"):
            self.assertTrue(win.activate(self.lay))
        self.assertEqual([c.args[0] for c in powershell.call_args_list], [
            ["-ExecutionPolicy", "RemoteSigned", "-File", self.lay.app / "v13_service.ps1",
             "-Mode", mode] for mode in ("check", "install")])

    def test_missing_and_conflicting(self):
        win.guard_state(self.lay, NO_TASK)
        with self.assertRaises(win.Stop):
            win.guard_state(self.lay, ACTIVE)
        write(self.lay.home / "settings.bin")
        with self.assertRaises(win.Stop):
            win.guard_state(self.lay, NO_TASK)

    def test_disabled_no_changes(self):
        mock_existing(self.lay)
        for state in [dict(ACTIVE, task="disabled"), ACTIVE]:
            if state == ACTIVE:
                write(self.lay.private / "disabled")
            with self.assertRaises(win.Stop) as err:
                win.guard_state(self.lay, state)
            self.assertEqual(err.exception.step, "paused")

    def test_incomplete_route_and_modified_app(self):
        mock_existing(self.lay)
        win.guard_state(self.lay, ACTIVE)
        win.verify_app(self.lay, fake_files(self.lay)[0])
        write(self.lay.app / "extra.py")
        with self.assertRaises(win.Stop):
            win.verify_app(self.lay, fake_files(self.lay)[0])
        (self.lay.private / "personal.dpapi").unlink()
        with self.assertRaises(win.Stop):
            win.guard_state(self.lay, ACTIVE)

    def prerequisites(self, state):
        self.mock("inventory", return_value=state)
        self.mock("sources", side_effect=fake_files)
        self.mock("kit_files", return_value=True)
        self.mock("magpie_ready", return_value=True)
        self.mock("sdk_ready", return_value=True)

    def test_check_fresh_does_not_change_disk(self):
        self.prerequisites(NO_TASK)
        for name in ["secure", "prepare_sdk", "run_module", "build_app", "activate", "pair"]:
            self.mock(name, side_effect=AssertionError(name))
        with self.assertRaises(win.Stop) as err:
            win.execute(self.lay, False, {})
        self.assertEqual(err.exception.step, "install")
        self.assertFalse(self.lay.root.exists())

    def test_check_ready_never_activates(self):
        mock_existing(self.lay)
        self.prerequisites(ACTIVE)
        secure = self.mock("secure")
        folders = self.mock("folders")
        child = self.mock("run_module", return_value=0)
        self.mock("local_health", return_value=True)
        for name in ["prepare_sdk", "owner_steps", "build_app", "activate", "pair"]:
            self.mock(name, side_effect=AssertionError(name))
        result = {}
        win.execute(self.lay, False, result)
        self.assertTrue(all(result.values()))
        secure.assert_called_once_with(self.lay, False)
        folders.assert_called_once_with(self.lay, False)
        child.assert_called_once_with(self.lay, "verify")

    def test_resume_launch_declined(self):
        mock_existing(self.lay)
        self.mock("inventory", return_value=NO_TASK)
        self.mock("run_module", return_value=3)
        with self.assertRaises(win.Stop) as err:
            win.activate(self.lay)
        self.assertEqual(err.exception.step, "activate")

    def test_idempotent_apply(self):
        mock_existing(self.lay)
        self.prerequisites(ACTIVE)
        self.mock("secure")
        self.mock("folders")
        child = self.mock("run_module", return_value=0)
        self.mock("local_health", return_value=True)
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.lay.root.rglob("*") if p.is_file()}
        win.execute(self.lay, True, {})
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns)
                                  for p in self.lay.root.rglob("*") if p.is_file()})
        self.assertEqual([call.args[1] for call in child.call_args_list], ["sdk_test", "alpha_test", "identity", "verify"])

    def test_install_sequence(self):
        self.mock("inventory", side_effect=[NO_TASK, ACTIVE])
        self.mock("sources", side_effect=fake_files)
        self.mock("kit_files", return_value=True)
        self.mock("magpie_ready", return_value=True)
        self.mock("secure", side_effect=lambda lay, _: lay.private.mkdir(parents=True))
        self.mock("folders")
        self.mock("prepare_sdk")
        self.mock("build_app", side_effect=fake_app)
        child = self.mock("run_module", return_value=0)
        self.mock("owner_steps", side_effect=lambda lay: [write(lay.private / (n + ".dpapi"))
                                                           for n in ("device", "policy", "personal")])
        self.mock("local_health", return_value=True)
        activate = self.mock("activate", return_value=True)
        result = {}
        win.execute(self.lay, True, result)
        activate.assert_called_once()
        self.assertTrue(all(result.values()))
        self.assertEqual([call.args[1] for call in child.call_args_list], ["sdk_test", "verify"])

    def test_interrupted_pairing_not_retried(self):
        self.mock("kit_files", return_value=True)
        write(self.lay.private / "pairing/ready.flag")
        with self.assertRaises(win.Stop) as err:
            win.pair(self.lay)
        self.assertEqual(err.exception.step, "ble_attempt")

    def test_route_for_personal_account_only(self):
        record = dict(session=SID)
        conf = dict(owner="simulation", account="user", bot="echo", rooms=["a"])
        self.assertEqual(win.route_value(OTHER, record, conf),
                         dict(owner="simulation", account="user", bot="echo", session=OTHER))
        for value in (SID, None, "abc", str(uuid.UUID(int=1, version=1))):
            with self.assertRaises(win.Stop):
                win.route_value(value, record, conf)

    def test_hint_uses_only_private_ciphertext(self):
        decrypt = Mock(return_value=SID.encode())
        self.assertIsNone(win.route_hint(self.lay.private, decrypt))
        decrypt.assert_not_called()
        path = self.lay.data / "muse-setup-private/personal-session.dpapi"
        write(path, b"ciphertext")
        self.assertEqual(win.route_hint(self.lay.private, decrypt), SID)
        decrypt.assert_called_once_with(b"ciphertext", True)
        decrypt.side_effect = ValueError("never-print-this")
        with self.assertRaises(win.Stop) as err:
            win.route_hint(self.lay.private, decrypt)
        self.assertNotIn("never-print-this", err.exception.message)

    def test_hint_cannot_override_local_consent(self):
        store = NS(path=self.lay.private / "personal.dpapi", save=Mock())
        self.mock("binding", return_value=(dict(session=OTHER), dict(owner="a", account="b", bot="c"), NS(), store))
        self.mock("route_hint", return_value=SID)
        self.mock("check_sidechat", new=Mock(return_value=None))
        consent = Mock(return_value=False)
        prompt = Mock(side_effect=AssertionError("hint should remove the need to type"))
        modules = {
            "tkinter": NS(simpledialog=NS(askstring=prompt), messagebox=NS(askokcancel=consent)),
            "v13_local": NS(ROOT=self.lay.private, check_account=Mock(), exclusive=Mock(), protect=Mock()),
            "v13_resident": NS(Scope=Mock()),
        }
        with patch.dict(sys.modules, modules), patch.object(win.asyncio, "run"), self.assertRaises(win.Stop):
            win.setup_route(NS())
        consent.assert_called_once()
        self.assertIn(SID, consent.call_args.args[1])
        store.save.assert_not_called()

    def test_only_confirmed_old_401_enters_rotation(self):
        api = Mock()
        async def inline(fn, *args):
            return fn(*args)
        modules = {"v6_link": NS(sdk=lambda: (None, api)),
                   "v6_vault": NS(select=Mock(), API="test", HOST="test")}
        with patch.dict(sys.modules, modules), patch.object(win.time, "time", return_value=NOW), \
                patch.object(win.asyncio, "to_thread", new=inline):
            for code, age, expected in [(401, 120, win.AccessExpired), (401, 119, win.Stop),
                                        (403, 400, win.Stop), (503, 400, win.Stop), (None, 400, win.Stop)]:
                api.fetch_vms_with_status.return_value = (None, code)
                record = dict(saved=NOW - age, access="fixture")
                with self.subTest(code=code, age=age), self.assertRaises(expected):
                    run_inline(win.check_sidechat(record, SID, lambda: True))
            api.fetch_vms_with_status.return_value = (None, 401)
            with self.assertRaises(win.Stop):
                run_inline(win.check_sidechat(record, SID, Mock(side_effect=[True, False])))
        api.refresh_device_token.assert_not_called()

    def test_rotation_reuses_runtime_and_preserves_ambiguous_fence(self):
        if not win.SOURCE.is_dir():
            self.skipTest("requires local-bridge in full checkout")
        with patch.object(sys, "path", [str(win.SOURCE), *sys.path]), patch.dict(sys.modules):
            import release_runtime as runtime
            record = dict(purpose=runtime.PURPOSE, origin="independent-pairing", node="gadget-000000",
                          vm="fixture", session=OTHER, access="fixture-access", refresh="fixture-refresh",
                          sdk="fixture-sdk", saved=NOW - 180)
            api = Mock()
            state = [record]
            store = NS(load=lambda: state[0], save=lambda item: state.__setitem__(0, item))
            modules = {"v6_link": NS(sdk=lambda: (None, api)), "v13_local": NS(
                ROOT=self.lay.private, Sealed=lambda _: store, device=runtime.device,
                exclusive=lambda _: contextlib.nullcontext())}
            with patch.dict(sys.modules, modules):
                tokens = dict(access_token="updated-access", refresh_token="updated-refresh")
                api.refresh_device_token.return_value = tokens, 200
                with self.assertRaises(win.Stop):
                    win.refresh_route_identity(record, lambda: False)
                api.refresh_device_token.assert_not_called()
                updated = win.refresh_route_identity(record, lambda: True)
                self.assertEqual(updated, state[0])
                self.assertEqual(updated["session"], OTHER)
                self.assertEqual(updated["access"], "updated-access")
                self.assertEqual(updated["refresh"], "updated-refresh")
                api.refresh_device_token.assert_called_once()
                for reply in [(None, None), (None, 503), (None, 401), ({}, 200), TimeoutError()]:
                    state[0] = record
                    api.refresh_device_token.reset_mock()
                    api.refresh_device_token.side_effect = [reply]
                    with self.subTest(reply=reply):
                        for _ in range(2):
                            with self.assertRaises(win.Stop) as error:
                                win.refresh_route_identity(record, lambda: True)
                            self.assertEqual(error.exception.code, 4)
                        self.assertTrue(state[0]["rotating"])
                        api.refresh_device_token.assert_called_once()

    def test_resumed_route_checks_same_session_and_still_requires_consent(self):
        old = dict(session=OTHER, access="old")
        new = dict(old, access="renewed")
        conf = dict(owner="a", account="b", bot="c")
        store = NS(path=self.lay.private / "personal.dpapi", save=Mock())
        current = [old]
        self.mock("binding", side_effect=lambda: (current[0], conf, NS(), store))
        self.mock("route_hint", return_value=SID)
        def refresh(record, guard):
            self.assertTrue(guard())
            current[0] = new
            return new
        rotate = self.mock("refresh_route_identity", side_effect=refresh)
        checked = []
        async def check(record, sid, guard):
            self.assertTrue(guard())
            checked.append((record, sid))
            if record == old:
                raise win.AccessExpired()
        self.mock("check_sidechat", new=check)
        consent = Mock(return_value=False)
        modules = {"tkinter": NS(simpledialog=NS(), messagebox=NS(askokcancel=consent)),
                   "v13_local": NS(ROOT=self.lay.private, check_account=Mock(),
                                   exclusive=Mock(), protect=Mock()),
                   "v13_resident": NS(Scope=lambda *_: NS(check=lambda: True))}
        with patch.dict(sys.modules, modules), patch.object(win.asyncio, "run", new=run_inline), \
                self.assertRaises(win.Stop):
            win.setup_route(NS())
        self.assertEqual(checked, [(old, SID), (new, SID)])
        rotate.assert_called_once()
        consent.assert_called_once()
        store.save.assert_not_called()

    def test_check_only_reads_magpie_policy_and_route(self):
        probe = self.mock("command", return_value=(0,b""))
        self.assertTrue(win.magpie_ready())
        command = probe.call_args.args[0]
        self.assertIn("policy();account()",command[-2])
        self.assertNotIn("exchange",command[-2])
        probe.return_value = (1,b"")
        self.assertFalse(win.magpie_ready())
        probe.side_effect = OSError("gateway unavailable")
        self.assertFalse(win.magpie_ready())

    def test_ble_crlf_and_lf_are_equivalent(self):
        self.mock("SOURCE", new=self.lay.root)
        path = self.lay.pair / "pair_bumble.py"
        write(self.lay.pair / ".venv/Scripts/python.exe")
        write(self.lay.pair / "musegadget/__init__.py", b"pass\r\n")
        manifest = {name: win.digest(b"pass\r\n") for name in ("pair_bumble.py", "musegadget/__init__.py")}
        write(self.lay.root / "v6_pair_hashes.json", json.dumps(manifest).encode())
        for endings in [b"\r\n", b"\n"]:
            write(path, b"pass" + endings)
            self.assertTrue(win.kit_files(self.lay))
        write(path, b"another\n")
        self.assertFalse(win.kit_files(self.lay))

    def test_echo_only_inbound_no_content(self):
        room = "direct"
        rows = [dict(sender_id="owner", server_id="1"), dict(sender_id=room, server_id="2", is_send=1),
                dict(sender_id=room, server_id="3", text="private-fixture")]
        client = NS(account="owner", query=Mock(return_value=dict(messages=rows)))
        verify = Mock()
        def fp(s):
            return hashlib.sha256(s.encode()).hexdigest()
        modules = {"extensions": NS(_rows=lambda d, n: d[n]), "live": NS(check_owner=verify),
                   "v13_feed": NS(identifier=lambda row: row["server_id"],
                                    revoked=lambda row: False, scoped=lambda *args: None),
                   "echo_filter": NS(fingerprint=fp)}
        with patch.dict(sys.modules, modules):
            self.assertEqual(win.inbound(client, room), dict(roomHash=fp(room), rawHash=fp("3")))
            verify.assert_called_once()
            rows.pop()
            for name in ("direct", "owner", "group@chatroom"):
                with self.assertRaises(win.Stop):
                    win.inbound(client, name)
        self.assertEqual(client.query.call_count, 2)

    def test_health_is_not_just_a_process(self):
        pulse = dict(stage="online", grant="grant", time=NOW, alpha=True, muse=True, analysis_only=True,
                     scheduled_ready=True, immediate=True, magpie_online=True, route_unavailable=False,
                     gaps=0, send_unknown=0, unknown=0, incomplete=False)
        with patch.dict(sys.modules, {"release_policy": NS(key=lambda _: "grant")}):
            self.assertTrue(win.healthy(pulse, {}, NOW))
            legacy = dict(pulse, npu_online=True, guard_online=True)
            del legacy["magpie_online"]
            self.assertFalse(win.healthy(legacy, {}, NOW))
            self.assertFalse(win.healthy(dict(legacy, magpie_online=False), {}, NOW))
            self.assertTrue(win.healthy(dict(pulse, unknown=2, wake_pending=0), {}, NOW))
            self.assertFalse(win.healthy(dict(pulse, unknown=2, wake_pending=1), {}, NOW))
            self.assertFalse(win.healthy(dict(pulse, privacy_retry=1), {}, NOW))
            for change in [dict(time=NOW - 45), dict(time=NOW + 1), dict(stage="waiting_alpha"),
                           dict(gaps=1), dict(unknown=1), dict(send_unknown=1), dict(grant="different"),
                           dict(immediate=False), dict(magpie_online=False),
                           dict(route_unavailable=True)]:
                self.assertFalse(win.healthy(dict(pulse, **change), {}, NOW))
        info = dict(mode="live", stream="LIVE", updated=NOW, release="14", reviewSource="scheduled",
                    delivery="event+fallback", echoFilter=True, exportEnabled=False)
        self.assertTrue(win.tray_ok(info, NOW))
        for change in [dict(updated=NOW - 30), dict(exportEnabled=True), dict(stream="OFFLINE"),
                       dict(delivery="scheduled"), dict(echoFilter=False)]:
            self.assertFalse(win.tray_ok(dict(info, **change), NOW))


if __name__ == "__main__":
    def offline(event, args):
        if event in ("socket.connect", "socket.sendto", "socket.getaddrinfo", "socket.bind",
                     "subprocess.Popen", "os.system", "os.startfile", "winreg.SetValue"):
            raise AssertionError("External effects forbidden in this suite")
    sys.addaudithook(offline)
    unittest.main()
