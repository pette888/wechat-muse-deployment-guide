"""Offline tests. No real downloads, driver access, or environment changes."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
RUN_FIXTURE = subprocess.run


def load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


npu = load("npu_setup")
exporter = load("npu_export")


def sig(data):
    return dict(size=len(data), sha256=hashlib.sha256(data).hexdigest())


def replies(device="NPU.0", mask="[secret_1]"):
    texts = [npu.SAMPLE, "验证码是" + mask + "。", npu.SAMPLE]
    extra = dict(ready=True, device="npu", spans=[[npu.GUARD_PROBE.index("qa12"),
                 npu.GUARD_PROBE.index("。"),"private_email",.97]])
    return b"".join(json.dumps(dict(device=device, chunks=[[len(probe), output]], guard=extra)).encode() + b"\n"
                    for probe, output in zip(npu.PROBES, texts))


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.dest = self.temp / "model"
        self.checks = dict(assets=False, device=False, inference=False, reused=False)
        self.ctx = contextlib.ExitStack()
        self.addCleanup(self.ctx.close)
        self.ctx.enter_context(patch.object(npu, "BRIDGE", Path(__file__)))
        self.ctx.enter_context(patch.object(npu.shutil, "disk_usage", return_value=SimpleNamespace(free=8*1024**3)))
        self.network = self.ctx.enter_context(patch.object(npu.urllib.request, "build_opener",
                                                         side_effect=AssertionError("network")))
        self.process = self.ctx.enter_context(patch.object(npu.subprocess, "run",
                                                         side_effect=AssertionError("subprocess")))

    def fake_runtime(self):
        lock = {"python": {"files": {"python.exe": sig(b"stub")}},
                "guard": {"repository":"example/guard", "revision":"a"*40,
                          "files":{"model.onnx":sig(b"test-guard")}},
                "wheels": [{"package": "example", "version": "1.0"}],
                "pii": {"files": {"README.md": sig(b"model")}},
                "onw-inspect": {"files": {"onw/__init__.py": sig(b"onw")}},
                "onw-safety4": {"engine.json": sig(b"graph")}}
        self.ctx.enter_context(patch.object(npu, "read_lock", return_value=lock))

        def write(path, data):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        def bootstrap(root, temp, lock):
            write(root / npu.PY / "python.exe", b"stub")
            write(root / npu.SITE / "example-1.0.dist-info/METADATA", b"test")

        def fetch(root, lock, folder):
            if folder == "pii":
                write(root / folder / "README.md", b"model")
            elif folder == "onw-inspect":
                write(root / folder / "onw/__init__.py", b"onw")
            else:
                self.fail(folder)

        def worker(root, step, data=b"", timeout=None):
            if step == "device":
                return b""
            if step == "export":
                write(root / "onw-safety4/engine.json", b"graph")
                return b""
            self.assertEqual(step, "smoke")
            self.assertEqual([json.loads(x) for x in data.splitlines()], [[x,npu.GUARD_PROBE] for x in npu.PROBES])
            return replies()

        self.boot = self.ctx.enter_context(patch.object(npu, "bootstrap", side_effect=bootstrap))
        self.fetch = self.ctx.enter_context(patch.object(npu, "fetch_repo", side_effect=fetch))
        self.guard_fetch = self.ctx.enter_context(patch.object(
            npu,"download",side_effect=lambda url,record,dest:write(dest,b"test-guard")))
        self.worker = self.ctx.enter_context(patch.object(npu, "worker", side_effect=worker))

    def test_lock_and_expected_layout(self):
        lock = npu.read_lock()
        self.assertEqual(lock["schema"], 1)
        self.assertEqual(len(lock["wheels"]), 35)
        self.assertEqual(len(lock["onw-safety4"]), 19)
        self.assertEqual(len(lock["pii"]["files"]), 9)
        self.assertEqual(len(lock["onw-inspect"]["files"]), 78)
        spec = importlib.util.spec_from_file_location("v14_guard", HERE.parent / "local-bridge/v14_guard.py")
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        self.assertEqual(guard.REVISION,lock["guard"]["revision"])
        self.assertEqual(guard.FILES,{k:d["sha256"] for k,d in lock["guard"]["files"].items()})
        for item in lock["wheels"]:
            self.assertTrue(item["url"].startswith("https://files.pythonhosted.org/packages/"))
            self.assertTrue(item["url"].endswith(".whl"))
            self.assertRegex(item["sha256"], "^[0-9a-f]{64}$")
        for item in (lock["onw-inspect"], lock["pii"]):
            self.assertRegex(item["revision"], "^[0-9a-f]{40}$")
            for name in item["files"]:
                self.assertNotIn("..", name)
                self.assertFalse(name.startswith("/"))
                self.assertNotIn(":", name)

    def test_lock_tamper(self):
        changed = self.temp / "test.json"
        changed.write_bytes(b"{}")
        with patch.object(npu, "LOCK", changed), self.assertRaises(npu.Stop):
            npu.read_lock()

    def test_paths(self):
        self.assertEqual(npu.windows_path(r"D:\MuseBridge").name, "MuseBridge")
        for path in ("D:\\", "relative", r"\\host\share\x", "D:bridge", r"D:\ok\..\bad",
                     r"D:\x:stream", r"D:\bad.", r"D:\NUL.txt", r"D:\a\\b", r"D:\%HOME%"):
            with self.subTest(path=path), self.assertRaises(npu.Stop):
                npu.windows_path(path)

    def test_no_arguments_echo(self):
        for args in (["--json", "--unknown=PRIVATE"], ["--json", "--root", "PRIVATE"],
                     ["--json", "--root", "D:/MuseBridge", "--ap"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(npu.main(args), 2)
            self.assertNotIn("PRIVATE", out.getvalue())
            self.assertEqual(json.loads(out.getvalue())["status"], "invalid")

    def test_missing_check_no_writes(self):
        with self.assertRaises(npu.Stop) as exc:
            npu.prepare(self.dest, False, self.checks)
        self.assertEqual(exc.exception.code, 3)
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_incomplete_checkout_before_download(self):
        self.fake_runtime()
        with patch.object(npu,"GUARD_MODULE",self.temp/"missing.py"),self.assertRaises(npu.Stop) as exc:
            npu.prepare(self.dest,True,self.checks)
        self.assertEqual(exc.exception.step,"source")
        self.boot.assert_not_called()
        self.guard_fetch.assert_not_called()

    def test_guard_device_status_consistent(self):
        def packet(device):
            rows=[json.loads(x) for x in replies().splitlines()]
            for row in rows:
                row["guard"].update(device=device,ready=False)
            return b"".join(json.dumps(row).encode()+b"\n" for row in rows)
        with patch.object(npu,"worker",return_value=packet("cpu")):
            npu.smoke(self.temp)
        with patch.object(npu,"worker",return_value=packet("npu")),self.assertRaises(npu.Stop):
            npu.smoke(self.temp)

    def test_apply_then_reuse(self):
        self.fake_runtime()
        npu.prepare(self.dest, True, self.checks)
        self.assertTrue(self.checks["inference"])
        self.assertFalse(self.checks["reused"])
        self.assertEqual([call.args[1] for call in self.worker.call_args_list], ["device", "export", "smoke"])
        check = dict(inference=False)
        npu.prepare(self.dest, False, check)
        self.assertTrue(check["reused"])
        self.assertFalse(check["inference"])
        self.assertEqual(self.worker.call_count, 3)
        npu.prepare(self.dest, True, self.checks)
        self.assertTrue(self.checks["reused"])
        self.boot.assert_called_once()
        self.assertEqual(self.worker.call_count, 5)

    def test_incomplete_target_never_overwritten(self):
        self.fake_runtime()
        self.dest.mkdir()
        marker = self.dest / "existing"
        marker.write_bytes(b"preserve")
        with self.assertRaises(npu.Stop):
            npu.prepare(self.dest, True, self.checks)
        self.boot.assert_not_called()
        self.assertEqual(marker.read_bytes(), b"preserve")

    def test_guard_isolated_install_and_repair(self):
        self.fake_runtime()
        npu.prepare(self.dest,True,self.checks)
        folder = npu.guard_dir(self.dest,npu.read_lock())
        self.assertTrue(self.guard_fetch.call_args.args[0].endswith("/fp32/model.onnx"))
        folder.rename(folder.with_name("previous"))
        with self.assertRaises(npu.Stop) as missing:
            npu.prepare(self.dest,False,{})
        self.assertEqual((missing.exception.code,missing.exception.step),(3,"guard"))
        self.guard_fetch.assert_called_once()
        npu.prepare(self.dest,True,{})
        self.assertEqual(self.guard_fetch.call_count,2)
        self.boot.assert_called_once()
        self.assertTrue((folder.parent/"previous"/"model.onnx").is_file())
        (folder/"model.onnx").write_bytes(b"invalid")
        with self.assertRaises(npu.Stop):
            npu.prepare(self.dest,True,{})
        self.assertEqual((folder/"model.onnx").read_bytes(),b"invalid")
        self.assertEqual(self.guard_fetch.call_count,2)

    def test_bad_guard_offsets_do_not_pass_smoke(self):
        for info in [None,{},dict(ready=True,device="npu",spans=[[0,1,"private_email",1.0]])]:
            data=b"".join(json.dumps(dict(json.loads(x),guard=info)).encode()+b"\n" for x in replies().splitlines())
            with patch.object(npu,"worker",return_value=data),self.assertRaises(npu.Stop):
                npu.smoke(self.temp)

    def test_corruption_blocks_execution(self):
        self.fake_runtime()
        npu.prepare(self.dest, True, {})
        self.worker.reset_mock()
        (self.dest / "onw-safety4/engine.json").write_bytes(b"wrong")
        with self.assertRaises(npu.Stop) as exc:
            npu.prepare(self.dest, True, {})
        self.assertEqual(exc.exception.step, "graphs")
        self.worker.assert_not_called()

    def test_failed_device_check_stops_before_weights(self):
        self.fake_runtime()
        self.worker.side_effect = npu.Stop("device", "offline", 3)
        with self.assertRaises(npu.Stop):
            npu.prepare(self.dest, True, {})
        self.assertEqual([c.args[2] for c in self.fetch.call_args_list], ["onw-inspect"])
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_concurrent_prepare(self):
        self.fake_runtime()
        flag = self.temp / ".muse-pii-qwen-08b.installing"
        flag.write_bytes(b"preserve")
        with self.assertRaises(npu.Stop) as exc:
            npu.prepare(self.dest, True, {})
        self.assertEqual(exc.exception.step, "busy")
        self.boot.assert_not_called()
        self.assertEqual(flag.read_bytes(), b"preserve")

    def test_race_does_not_replace_new_target(self):
        self.fake_runtime()
        with patch.object(npu, "smoke", side_effect=lambda _: self.dest.mkdir()), self.assertRaises(npu.Stop):
            npu.prepare(self.dest, True, {})
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_no_partial_publish_on_failure(self):
        self.fake_runtime()
        with patch.object(npu, "smoke", side_effect=npu.Stop("smoke", "failed")), self.assertRaises(npu.Stop):
            npu.prepare(self.dest, True, self.checks)
        self.assertFalse(self.checks["inference"])
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_result_fails_closed(self):
        for response in (replies("CPU"), replies("NPU.1"), replies(mask=npu.TEST_CODE),
                         replies(mask=""), b"{}\n", b"bad\n" * 3):
            with patch.object(npu, "worker", return_value=response), self.assertRaises(npu.Stop):
                npu.smoke(self.temp)

    def test_process_protocol(self):
        self.process.side_effect = None
        self.process.return_value = subprocess.CompletedProcess([], 0, stdout=replies())
        with patch.object(npu, "environment", return_value={}):
            npu.smoke(self.temp)
        cmd = self.process.call_args.args[0]
        self.assertEqual(cmd[1:6], ["-I", "-B", "-X", "utf8", "-S"])
        self.assertNotIn(npu.TEST_CODE, str(cmd))
        self.assertIn(npu.TEST_CODE.encode(), self.process.call_args.kwargs["input"])
        self.assertEqual(self.process.call_args.kwargs["stderr"], subprocess.DEVNULL)

    def test_worker_filter_entrypoint(self):
        # Run only a local synthetic bridge with the host Python. No OpenVINO imports.
        stub = self.temp / "stub.py"
        stub.write_text("""import json, sys
from pathlib import Path
def main():
    assert ROOT == Path.cwd() and PYTHON.is_relative_to(ROOT)
    assert sys.argv[1:] == ['--filter']
    for line in sys.stdin:
        text, probe = json.loads(line)
        masked = text.replace('246810', '[secret_1]')
        extra = dict(ready=True,device='npu',spans=[[probe.index('qa12'),probe.index('。'),'private_email',.97]])
        print(json.dumps(dict(device='NPU.0', chunks=[[len(text), masked]], guard=extra)))
    return 0
""", encoding="utf8")
        def run_fixture(root, args, step, timeout, data):
            return RUN_FIXTURE([sys.executable, "-I", "-B", "-X", "utf8", *args],
                               cwd=root, input=data, capture_output=True, check=True,
                               timeout=15).stdout
        with patch.object(npu, "BRIDGE", stub), patch.object(npu, "run", side_effect=run_fixture):
            npu.smoke(self.temp)

    def test_download_range_retry(self):
        self.network.side_effect = None
        opener = self.network.return_value
        responses = []
        for data, start in ((b"abc", 0), (b"d", 3), (b"def", 3)):
            response = io.BytesIO(data)
            response.status = 206
            response.headers = {"Content-Range": f"bytes {start}-{start+2}/6"}
            responses.append(response)
        opener.open.side_effect = responses
        with patch.object(npu, "BLOCK", 3), patch.object(npu.time, "sleep"):
            dest = self.temp / "model.safetensors"
            npu.download("https://example.invalid/model", sig(b"abcdef"), dest)
        self.assertEqual(dest.read_bytes(), b"abcdef")
        self.assertEqual([call.args[0].get_header("Range") for call in opener.open.call_args_list],
                         ["bytes=0-2", "bytes=3-5", "bytes=3-5"])

    def test_download_hash_rejection(self):
        self.network.side_effect = None
        response = io.BytesIO(b"fake")
        response.status = 200
        self.network.return_value.open.return_value = response
        with self.assertRaises(npu.Stop):
            npu.download("https://example.invalid/file", sig(b"real"), self.temp / "file")
        with self.assertRaises(npu.Stop):
            npu.download("http://example.invalid/file", sig(b"real"), self.temp / "other")
        with self.assertRaises(npu.Stop):
            npu.SecureRedirect().redirect_request(None, None, 302, "", {}, "http://example.invalid/file")

    def test_archive_and_path_traversal(self):
        for i, name in enumerate(["python/python.exe", "python/../../bad", "unexpected/a", "python/D:/bad"]):
            folder = self.temp / str(i)
            folder.mkdir()
            archive = folder / "archive"
            with tarfile.open(archive, "w:gz") as tar:
                member = tarfile.TarInfo(name)
                member.size = 4
                tar.addfile(member, io.BytesIO(b"stub"))
            if i == 0:
                npu.unpack_python(archive, folder / "runtime")
                self.assertEqual((folder / "runtime/python.exe").read_bytes(), b"stub")
            else:
                with self.assertRaises(npu.Stop):
                    npu.unpack_python(archive, folder / "runtime")
        self.assertFalse((self.temp / "bad").exists())

    def test_isolated_export_parameters(self):
        # Exercise the adapter with a tiny in-memory API double, no NPU library.
        config = {"model_type": "qwen3_5_text", "tie_word_embeddings": True}
        weights = SimpleNamespace(where={f"model.language_model.{i}": "stub" for i in range(320)})
        weights.where["model.visual.0"] = "ignore"
        qwen = SimpleNamespace(text_config=lambda _: config, Checkpoint=lambda _: weights,
                               prefix=lambda _: "model.language_model.", export=Mock())
        ir = SimpleNamespace(weight=Mock(), rmsnorm=Mock(), f32c=Mock(), i64=Mock())
        ops = SimpleNamespace()
        modules = {"onw": SimpleNamespace(ir=ir), "onw.ir": ir,
                   "onw.models": SimpleNamespace(qwen3_5_moe=qwen),
                   "openvino": SimpleNamespace(opset13=ops), "openvino.opset13": ops,
                   "numpy": SimpleNamespace()}
        (self.temp / "tmp").mkdir()
        with patch.dict(sys.modules, modules):
            exporter.export(self.temp)
        self.assertEqual(len(weights.where), 320)
        self.assertEqual(config["mtp_num_hidden_layers"], 0)
        self.assertEqual(qwen.export.call_args.kwargs,
                         dict(sizes=(1, 4), T=1024, fmt="q4g128", dn_fmt="q8g128",
                              attn_fmt="q8", norm_maxscale=True, mtp_fmt=None))

    def test_exporter_offline(self):
        for event in ("socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.startfile", "os.system"):
            with self.assertRaises(PermissionError):
                exporter.offline(event, ())


if __name__ == "__main__":
    unittest.main()
