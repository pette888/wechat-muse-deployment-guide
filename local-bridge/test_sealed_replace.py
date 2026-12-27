"""Isolated Windows sharing tests. Never open a production store."""
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from release_runtime import Sealed, _store_lock


class SealedReplace(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        with patch("release_runtime.private_dir"):
            self.store = Sealed(Path(temp.name)/"fixture.bin")
        fake = patch("release_runtime.protect",side_effect=lambda buf,*a,**kw:buf)
        fake.start()
        self.addCleanup(fake.stop)
        self.store.save({"seq":1})

    @unittest.skipUnless(os.name=="nt","Windows file sharing")
    def test_rename_while_open_then_release(self):
        with self.store.path.open("rb") as reader:
            with patch("release_runtime.time.sleep",side_effect=lambda _:reader.close()) as wait:
                self.store.save({"seq":2})
                wait.assert_called()
        self.assertEqual(self.store.load(),{"seq":2})
        self.assertFalse(list(self.store.path.parent.glob("*.tmp")))

    def test_permanent_error_preserves_state(self):
        for code in (5,32,33,112):
            with self.subTest(winerror=code):
                error = OSError("synthetic")
                error.winerror = code
                with patch("release_runtime.os.replace",side_effect=error), patch("release_runtime.time.sleep") as wait:
                    with self.assertRaises(OSError):
                        self.store.save({"seq":2})
                    self.assertEqual(wait.call_count,0 if code==112 else 6)
                self.assertEqual(self.store.load(),{"seq":1})

    def test_read_releases_handle_before_decode(self):
        def decode(data,decrypt=False,**kw):
            if decrypt:
                self.store.save({"seq":2})
            return data
        with patch("release_runtime.protect",side_effect=decode):
            self.assertEqual(self.store.load(),{"seq":1})
        self.assertEqual(self.store.load(),{"seq":2})

    def test_reader_retries_sharing_violation_but_not_corruption(self):
        error = PermissionError("busy")
        error.winerror = 32
        with patch.object(self.store,"_read",side_effect=[error,self.store.path.read_bytes()]):
            self.assertEqual(self.store.load(),{"seq":1})
        with patch("release_runtime.time.sleep") as wait, patch("release_runtime.protect",side_effect=ValueError):
            with self.assertRaises(ValueError):
                self.store.load()
            wait.assert_not_called()

    @unittest.skipUnless(os.name=="nt","Windows named mutex")
    def test_same_store_reader_waits_while_other_store_is_available(self):
        started = Event()
        def read():
            started.set()
            return self.store.load()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with _store_lock(self.store.path):
                job = pool.submit(read)
                self.assertTrue(started.wait(2))
                self.assertFalse(Sealed(self.store.path.with_name("other.bin")).load())
                with self.assertRaises(TimeoutError):
                    job.result(timeout=.05)
            self.assertEqual(job.result(timeout=2),{"seq":1})
