"""Offline unit tests for BLE setup. No real USB, Bluetooth, Muse, pip or SDK."""
import contextlib
import io
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ble_setup as ble


class BleTests(unittest.TestCase):
    def setUp(self):
        stack = self.stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)))
        self.folder = self.root / ble.PRIVATE
        self.state = self.folder / "muse"
        self.pair = self.root / ble.PAIR
        self.checks = dict(kit=False, messaging=False)
        self.net = stack.enter_context(patch.object(ble.urllib.request, "urlopen",
                                                    side_effect=AssertionError("network")))
        self.run = stack.enter_context(patch.object(subprocess, "run",
                                                   side_effect=AssertionError("process")))
        self.cmd = stack.enter_context(patch.object(ble, "command", side_effect=AssertionError("process")))
        self.window = stack.enter_context(patch.object(ble, "open_window", side_effect=AssertionError("GUI")))
        self.radio = stack.enter_context(patch.object(ble, "radio_service", side_effect=AssertionError("radio")))
        stack.enter_context(patch.object(ble.windows, "system_dir", return_value=self.root / "System32"))
        self.secure = stack.enter_context(patch.object(ble, "secure", side_effect=self.fake_secure))

    @staticmethod
    def fake_secure(folder, create=False):
        if create:
            folder.mkdir(parents=True)
        elif not folder.is_dir():
            raise AssertionError()

    def write(self, path, data=b"stub"):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as f:
            f.write(data)

    def fake_env(self):
        self.write(self.pair / ble.PY)
        self.write(self.pair / ".venv/pyvenv.cfg", b"include-system-site-packages = false\n")
        self.write(self.pair / ble.SITE / "sample-1.dist-info/METADATA")

    def mock_kit(self):
        return self.stack.enter_context(patch.object(ble, "ensure_kit"))

    def completed(self, restored=True):
        for name in ble.TRIO:
            self.write(self.state / name)
        self.write(self.state / ".owner.lock", b"")
        self.write(self.folder / "radio.txt", b"1234:abcd")
        self.write(self.folder / "paired.flag", b"")
        if restored:
            self.write(self.folder / "restored.flag", b"")

    def test_pins(self):
        pins = ble.PINS.read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(ble.digest(pins), ble.PINS_SHA)
        self.assertEqual(len(pins.splitlines()), 17)
        for line in pins.decode("ascii").splitlines():
            self.assertRegex(line, r"^[a-z0-9-]+==[0-9.]+( --hash=sha256:[0-9a-f]{64})+$")
        self.assertRegex(ble.REV, r"^[0-9a-f]{40}$")

    def test_source_pin_and_crlf(self):
        data = b"sample\n"
        digest = ble.digest(b"sample\r\n")
        self.assertEqual(ble.check_bytes("demo", data, {"demo": digest}), b"sample\r\n")
        with self.assertRaises(ble.Stop):
            ble.check_bytes("demo", b"changed", {"demo": digest})

    def test_manifest_rejection(self):
        path = self.root / "hashes.json"
        self.write(path, b'{"unsafe":"file"}')
        with patch.object(ble, "MANIFEST", path), self.assertRaises(ble.Stop):
            ble.locked_files()

    def test_unexpected_modules_block(self):
        self.fake_env()
        pins = b"sample==1 --hash=unused\n"
        ble.check_env(self.pair, pins)
        self.write(self.pair / ble.SITE / "MuseGadget.py")
        with self.assertRaises(ble.Stop):
            ble.check_env(self.pair, pins)

    def test_no_existing_tools_check(self):
        with patch.object(ble, "locked_files", return_value=({}, b"")), self.assertRaises(ble.Stop) as exc:
            ble.execute(self.root, False, False, self.checks)
        self.assertEqual(exc.exception.code, 3)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_isolated_install_order(self):
        self.cmd.side_effect = None

        def fetch(dest, manifest):
            dest.mkdir()

        with patch.object(ble, "fetch_sources", side_effect=fetch), patch.object(ble, "check_sources"), \
                patch.object(ble, "check_env"):
            ble.provision_kit(self.pair, {}, b"stub")
        commands = [c.args[0] for c in self.cmd.call_args_list]
        self.assertIn("download", commands[0])
        self.assertIn("--require-hashes", commands[0])
        self.assertIn("venv", commands[1])
        self.assertIn("--copies", commands[1])
        self.assertIn("--no-index", commands[2])
        self.assertIn("--require-hashes", commands[2])
        self.assertEqual(commands[2][0], self.pair / ble.PY)

    def test_kit_only_never_checks_private_state(self):
        self.mock_kit()
        with patch.object(ble, "messaging_state", side_effect=AssertionError()):
            step, _ = ble.execute(self.root, True, False, self.checks)
        self.assertEqual(step, "kit")
        self.assertFalse(self.checks["messaging"])
        self.assertFalse(self.folder.exists())

    def test_no_pairing_in_check_mode(self):
        self.mock_kit()
        with self.assertRaises(ble.Stop) as exc:
            ble.execute(self.root, False, True, self.checks)
        self.assertEqual(exc.exception.code, 3)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_existing_state_never_read_or_repaired(self):
        self.completed()
        tools = self.mock_kit()
        with patch.object(Path, "read_bytes", side_effect=AssertionError("credential")):
            step, _ = ble.execute(self.root, True, True, self.checks)
        self.assertEqual(step, "messaging")
        self.assertTrue(self.checks["messaging"])
        tools.assert_not_called()

    def test_rejected(self):
        self.completed()
        self.write(self.state / "rejected.json")
        with self.assertRaises(ble.Stop) as exc:
            ble.execute(self.root, True, True, self.checks)
        self.assertEqual(exc.exception.step, "rejected")

    def test_partial_attempt(self):
        self.write(self.state / "sdk_token")
        with self.assertRaises(ble.Stop) as exc:
            ble.execute(self.root, True, True, self.checks)
        self.assertEqual(exc.exception.step, "partial")
        self.assertEqual((self.state / "sdk_token").read_bytes(), b"stub")

    def test_hard_link_not_accepted(self):
        self.completed()
        lstat = Path.lstat
        def simulate_link(p):
            info = lstat(p)
            if p.name == "identity.json":
                return SimpleNamespace(st_mode=info.st_mode, st_nlink=2)
            return info
        with patch.object(Path, "lstat", simulate_link), self.assertRaises(ble.Stop):
            ble.messaging_state(self.folder)

    def test_restore_only_resume(self):
        self.completed(False)
        self.mock_kit()
        with self.assertRaises(ble.Stop) as exc:
            ble.execute(self.root, False, True, self.checks)
        self.assertEqual(exc.exception.step, "restore")
        self.radio.side_effect = None
        self.radio.return_value = "winusb"
        with self.assertRaises(ble.Stop):
            ble.acknowledge_restore(self.folder)
        self.assertFalse((self.folder / "restored.flag").exists())
        self.radio.return_value = "bthusb"
        self.window.side_effect = lambda base: ble.acknowledge_restore(base / ble.PRIVATE)
        ble.execute(self.root, True, True, self.checks)
        self.assertTrue(self.checks["messaging"])

    def test_synthetic_first_pair_and_no_second_attempt(self):
        self.radio.side_effect = None
        self.radio.return_value = "winusb"
        events = queue.Queue()
        kit = SimpleNamespace(config=SimpleNamespace(_SDK_TOKEN=re.compile("synthetic")))

        def fake_pair(transport, state_dir, timeout_s, confirm):
            self.assertEqual(transport, "usb:1234:abcd")
            self.assertEqual(state_dir, self.state)
            self.assertFalse(confirm)
            kit.print_preflight(transport, SimpleNamespace(identity=SimpleNamespace(ble_name="demo")))
            for name in ("identity.json", "pairing.json"):
                self.write(state_dir / name)
            return True

        kit.pair = Mock(side_effect=fake_pair)
        ble.pair_new(kit, self.folder, "1234:abcd", "synthetic", events)
        self.assertEqual(events.get_nowait(), "demo")
        self.assertEqual(ble.messaging_state(self.folder), "restore")
        with self.assertRaises(ble.Stop):
            ble.pair_new(kit, self.folder, "1234:abcd", "synthetic", events)
        kit.pair.assert_called_once()
        self.assertEqual({p.name for p in self.state.iterdir()}, ble.TRIO)
        self.assertFalse((self.root / "outputs").exists())

    def test_cancelled_window_does_not_transfer(self):
        self.mock_kit()
        self.window.side_effect = None
        with self.assertRaises(ble.Stop) as exc:
            ble.execute(self.root, True, True, self.checks)
        self.assertEqual(exc.exception.code, 3)
        self.assertFalse(self.checks["messaging"])

    def test_failed_kit_attempt_blocks_next_run(self):
        self.radio.side_effect = None
        self.radio.return_value = "winusb"
        kit = SimpleNamespace(config=SimpleNamespace(_SDK_TOKEN=re.compile("synthetic")),
                              pair=Mock(return_value=False))
        with self.assertRaises(ble.Stop):
            ble.pair_new(kit, self.folder, "1234:abcd", "synthetic", queue.Queue())
        with self.assertRaises(ble.Stop) as exc:
            ble.execute(self.root, True, True, self.checks)
        self.assertEqual(exc.exception.step, "partial")

    def test_env_clean(self):
        with patch.dict(os.environ, {"MUSEGADGET_SDK_TOKEN": "secret", "PIP_INDEX_URL": "secret",
                                     "SSLKEYLOGFILE": "secret", "PYTHONPATH": "secret"}):
            self.assertNotIn("secret", ble.tools_env().values())

    def test_no_private_arguments(self):
        for argv in (["--json", "--root", "D:/MuseBridge", "--sdk-token", "SENSITIVE"],
                     ["--json", "--root", "SENSITIVE"],
                     ["--json", "--root", "D:/MuseBridge", "--mess"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(ble.main(argv), 2)
            self.assertNotIn("SENSITIVE", out.getvalue())
            self.assertEqual(json.loads(out.getvalue())["status"], "invalid")

    def test_hidden_subprocess_output(self):
        with patch.object(ble, "execute", side_effect=RuntimeError("PRIVATE")), \
                patch.object(ble, "validate_root", return_value=self.root):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(ble.main(["--json", "--root", "D:/MuseBridge"]), 4)
        self.assertNotIn("PRIVATE", out.getvalue())
        self.assertEqual(json.loads(out.getvalue())["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
