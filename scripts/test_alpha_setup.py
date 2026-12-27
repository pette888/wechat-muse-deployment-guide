"""Standalone, offline tests. No process enumeration, real installations, or network."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alpha_setup as setup


EMPTY = dict(running=[], listening=False, owner="")
SYNTHETIC = b"offline-installer-fixture"


class TestSetup(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.stack = stack
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "runtime"
        self.exe = self.root.parent / "mock-app/Alpha.exe"
        self.checks = {}
        self.script = self.replace("ps", side_effect=AssertionError("no PowerShell"))
        self.find = self.replace("installed_paths", return_value=[])
        self.stream = self.replace("stream_package", side_effect=AssertionError("no download"))
        self.zone = self.replace("mark_internet")
        self.replace("fixed", return_value=True)

    def replace(self, name, **kwargs):
        return self.stack.enter_context(patch.object(setup, name, **kwargs))

    def client(self, version="0.5.0", running=True, listener=True, owner=None):
        self.exe.parent.mkdir(parents=True)
        self.exe.write_bytes(b"File version fixture")
        resources = self.exe.parent / "resources"
        resources.mkdir()
        (resources / "app.asar").write_bytes(b"Archive fixture")
        self.replace("windows_path", side_effect=lambda path, **_: Path(path))
        self.find.return_value = [self.exe]
        self.script.side_effect = [
            dict(running=[str(self.exe)] * 3 if running else [], listening=listener,
                 owner=str(self.exe) if owner is None and listener else owner or ""),
            dict(name="Alpha", version=version),
        ]

    def staged(self):
        self.script.side_effect = None
        self.script.return_value = EMPTY
        self.replace("SHA256", new=hashlib.sha256(SYNTHETIC).hexdigest())
        self.stream.side_effect = lambda out: out.write(SYNTHETIC)
        return self.root / "tools/alpha" / setup.ASSET

    def stop(self, step, code=3, *, apply=True, explicit=None):
        with self.assertRaises(setup.Stop) as exc:
            setup.prepare(self.root, explicit, apply, self.checks)
        self.assertEqual((exc.exception.step, exc.exception.code), (step, code))

    def test_paths(self):
        self.assertEqual(setup.windows_path("E:/中文 助手").drive, "E:")
        self.assertEqual(setup.windows_path("C:/program files/Alpha/Alpha.exe", exe=True).name, "Alpha.exe")
        for path in ("C:/", "relative", "C:/foo/../bar", "C:/current.", "//server/share/x",
                     r"C:\test:data", r"X:\A'B", "X:/PRN", "X:/NUL"):
            with self.assertRaises(setup.Stop):
                setup.windows_path(path)
        with self.assertRaises(setup.Stop):
            setup.windows_path("C:/tools/other.exe", exe=True)

    def test_asset_is_windows_installer(self):
        self.assertEqual(setup.ASSET, "Alpha-0.5.0-x64-Installer.exe")
        self.assertEqual(setup.URL, "https://github.com/Alpha-zua/alpha-releases/releases/download/"
                                    "v0.5.0/Alpha-0.5.0-x64-Installer.exe")
        self.assertEqual(setup.SHA256, "6e49a7038a0aa3cd42f3d04c4f96172908f5e697ef6f746df5b86081b0ef1886")

    def test_cross_origin_redirects(self):
        handler = setup.TrustedRedirect()
        for url in ("http://github.com/file", "https://evil.invalid/path",
                    "https://github.com@other.invalid/path", "https://github.com.fake.invalid/"):
            with self.assertRaises(setup.Stop):
                handler.redirect_request(None, None, 302, "", {}, url)

    def test_read_only_missing(self):
        dest = self.staged()
        self.stop("prepare", apply=False)
        self.assertFalse(dest.exists())
        self.assertFalse(self.root.exists())
        self.stream.assert_not_called()

    def test_idempotent_download(self):
        dest = self.staged()
        self.stop("install")
        self.assertEqual(dest.read_bytes(), SYNTHETIC)
        stamp = dest.stat().st_mtime_ns
        self.stop("install")
        self.stop("install", apply=False)
        self.assertEqual(dest.stat().st_mtime_ns, stamp)
        self.stream.assert_called_once()
        self.zone.assert_called_once()
        self.assertTrue(self.checks["installer_verified"])

    def test_conflict_no_overwrite(self):
        dest = self.staged()
        dest.parent.mkdir(parents=True)
        dest.write_bytes(b"different")
        self.stop("installer", 4)
        self.assertEqual(dest.read_bytes(), b"different")
        self.stream.assert_not_called()

    def test_hash_mismatch_never_published(self):
        dest = self.staged()
        self.stream.side_effect = lambda out: out.write(b"incorrect")
        self.stop("installer", 4)
        self.assertFalse(dest.exists())
        self.zone.assert_not_called()

    def test_concurrent_appearance(self):
        dest = self.staged()
        self.zone.side_effect = lambda _: dest.write_bytes(b"other")
        self.stop("installer", 4)
        self.assertEqual(dest.read_bytes(), b"other")

    def test_interrupted_download(self):
        dest = self.staged()
        self.stream.side_effect = OSError("private-error")
        self.stop("download")
        self.assertFalse(dest.exists())

    def test_compatible_reuse(self):
        self.client()
        setup.prepare(self.root, None, True, self.checks)
        self.assertEqual(self.checks, dict(installed=True, compatible=True, running=True, listener=True))
        self.assertFalse(self.root.exists())
        self.stream.assert_not_called()

    def test_controller_path(self):
        self.client()
        self.replace("paths", return_value=(self.root, None))
        self.assertEqual(setup.ready_exe(self.root), self.exe)

    def test_inactive_needs_owner(self):
        self.client(running=False, listener=False)
        self.stop("start")
        self.stream.assert_not_called()

    def test_existing_client_api_not_ready(self):
        self.client(listener=False)
        self.stop("api")
        self.stream.assert_not_called()

    def test_invalid_version_no_downgrade(self):
        self.client(version="9.9.9")
        self.stop("version", 4)
        self.stream.assert_not_called()

    def test_listener_not_owned(self):
        self.client(owner="")
        self.stop("listener", 4)
        self.stream.assert_not_called()

    def test_running_elsewhere(self):
        self.client()
        self.stop("process", 4, explicit=self.root / "other/Alpha.exe")
        self.stream.assert_not_called()

    def test_ambiguous_locations(self):
        self.script.side_effect = [EMPTY]
        self.find.return_value = [self.exe, self.root / "second/Alpha.exe"]
        self.stop("selection")
        self.stream.assert_not_called()

    def test_cli_redaction(self):
        self.replace("paths", side_effect=ValueError("hidden-fixture"))
        for argv, result in [(["--root", "E:/a", "--ap"], 2), (["--root", "E:/a"], 4),
                             (["--root", "E:/a", "--token", "hidden-fixture"], 2)]:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(setup.main(argv + ["--json"]), result)
            text = output.getvalue()
            self.assertNotIn("hidden-fixture", text)
            self.assertEqual(len(text.splitlines()), 1)
            self.assertEqual(set(json.loads(text)), {"step", "status", "message", "checks"})


if __name__ == "__main__":
    def offline(event, _):
        if event.startswith(("socket.", "winreg.")) or event in (
                "os.system", "os.startfile", "subprocess.Popen", "urllib.Request"):
            raise AssertionError("external operation forbidden in tests")
    sys.addaudithook(offline)
    unittest.main()
