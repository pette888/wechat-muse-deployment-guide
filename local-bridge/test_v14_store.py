"""Generated data only. Exercise the resident's actual sealed journal path."""
import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

import v13_local as local
import v13_resident as resident
from release_runtime import Sealed, StoreBusy, _store_lock, exclusive
from v13_delivery import reserved
from test_v13 import Fake, event, ROOM, NOW
from test_release6 import profile


@unittest.skipUnless(os.name=="nt","Windows sharing semantics")
class StoreRecovery(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.record = profile()
        self.bot = local.fingerprint("fake-bridge")
        self.client = Fake()
        self.config = local.policy(self.record,self.client,self.bot,[ROOM],True,NOW)
        self.guard = Mock(return_value=True)
        self.store = Sealed(self.root/"journal-fixture.dpapi",retry_guard=self.guard)
        self.conn = resident.make(self.client,self.bot,self.config,self.record,self.store,
                                  lambda: True,lambda: NOW)
        self.addCleanup(self.conn.close)
        self.d = self.conn.desk

    def test_reader_outlasts_short_retry(self):
        # Hold an ordinary read handle across all six short sleeps.
        with self.store.path.open("rb") as reader:
            waits = []
            def release(delay):
                waits.append(delay)
                if len(waits)==7:
                    reader.close()
            with patch("release_runtime.time.sleep",side_effect=release):
                self.assertTrue(self.d.ingest(event()))
        self.assertGreaterEqual(len(waits),7)
        self.assertFalse(self.d.failed)
        self.assertEqual(self.store.load()["seq"],1)
        self.assertFalse(self.d.ingest(event()))
        self.assertFalse(list(self.root.glob("*.tmp")))
        self.guard.assert_called_once_with()

    def test_holds_worker_lock_but_releases_store_during_backoff(self):
        with exclusive(self.root), self.store.path.open("rb") as reader, ThreadPoolExecutor(max_workers=1) as pool:
            def release(delay):
                if delay<0.5:
                    return
                reader.close()
                with self.assertRaises(OSError), exclusive(self.root):
                    pass
                self.assertEqual(pool.submit(self.store.load).result(timeout=1)["seq"],0)
            with patch("release_runtime.time.sleep",side_effect=release):
                self.assertTrue(self.d.ingest(event()))
        self.guard.assert_called_once_with()

    def test_retry_is_bounded_and_fails_closed(self):
        with self.store.path.open("rb"), patch("release_runtime.time.sleep") as wait:
            with self.assertRaises(OSError):
                self.d.ingest(event())
        self.assertEqual([c.args[0] for c in wait.call_args_list if c.args[0]>=.5],[.5,1,2,4])
        self.assertEqual(self.guard.call_count,4)
        self.assertTrue(self.d.failed)
        self.assertEqual(self.store.load()["seq"],0)
        self.assertEqual(len(list(self.root.glob("*.tmp"))),1)

    def test_plain_denial_or_full_disk_no_extended_retry(self):
        for code in (5,112):
            with self.subTest(code=code):
                error = OSError("simulated")
                error.winerror = code
                with patch("release_runtime.os.replace",side_effect=error), patch("release_runtime.time.sleep") as wait:
                    with self.assertRaises(OSError):
                        self.store.save(dict(seq=9))
                self.assertEqual(wait.call_count,6 if code==5 else 0)
                self.guard.assert_not_called()
                self.assertEqual(self.store.load()["seq"],0)

    def test_typed_mutex_timeout_only(self):
        for kind in (TimeoutError,StoreBusy):
            with self.subTest(kind=kind):
                with patch("release_runtime._store_lock",side_effect=[kind(),_store_lock(self.store.path)]), \
                        patch("release_runtime.time.sleep") as wait:
                    if kind is TimeoutError:
                        with self.assertRaises(TimeoutError):
                            self.store.save(dict(seq=2))
                        wait.assert_not_called()
                    else:
                        self.store.save(dict(seq=3))
                        wait.assert_called_once_with(.5)
        self.guard.assert_called_once_with()
        self.assertEqual(self.store.load()["seq"],3)

    def test_no_ack_replay_or_second_snapshot(self):
        self.d.ingest(event())
        row = next(iter(self.d.state["rows"].values()))
        row.update(candidate=True,reviewed=True,notice=dict(state="unknown"))
        self.d.save()
        with self.store.path.open("rb") as reader:
            row["notice"]["state"] = "muse_ack"
            self.guard.side_effect = lambda: (reader.close(),True)[1]
            with patch("release_runtime.time.sleep"), patch("release_runtime.os.fsync",wraps=os.fsync) as sync:
                self.d.save()
            sync.assert_called_once()
        saved = next(iter(self.store.load()["rows"].values()))
        self.assertTrue(reserved(saved,NOW+86400))
        self.assertEqual(saved["notice"]["state"],"muse_ack")

    def test_failed_retry_preserves_ambiguous_send(self):
        self.d.ingest(event())
        row = next(iter(self.d.state["rows"].values()))
        row.update(candidate=True,reviewed=True,notice=dict(state="unknown"))
        self.d.save()
        self.guard.return_value = False
        with self.store.path.open("rb"), patch("release_runtime.time.sleep"):
            row["notice"]["state"] = "muse_ack"
            with self.assertRaises(ValueError):
                self.d.save()
        self.assertTrue(self.d.failed)
        saved = next(iter(self.store.load()["rows"].values()))
        self.assertTrue(reserved(saved,NOW+86400))
        self.assertEqual(saved["notice"]["state"],"unknown")


@unittest.skipUnless(os.name=="nt","Synthetic DPAPI identity and policy")
class ResidentStore(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.status = Sealed(self.root/"health.dpapi")
        self.identity = Sealed(self.root/"device.dpapi")
        self.record = profile()
        self.identity.save(self.record)
        self.bot = local.fingerprint("fake-bridge")
        self.client = Fake()
        self.now = int(time.time())
        self.config = local.policy(self.record,self.client,self.bot,[ROOM],True,self.now-1)
        self.policy = Sealed(self.root/"policy.dpapi")
        self.policy.save(self.config)
        (self.root/"settings.bin").touch()
        binding = self.root/self.config["account"][:24]
        binding.mkdir()
        self.filter = binding/"liuli-filter.json"
        self.filter.touch()

    def exercise(self,change,health=False):
        async def run(conn,identity,owner,scope,status):
            self.conn = conn
            self.addCleanup(conn.close)
            self.assertIsNone(identity.retry_guard)
            self.assertIsNone(scope.policy.retry_guard)
            self.assertEqual(owner,self.config["owner"])
            self.assertTrue(scope.check())
            self.store = status if health else conn.desk.db
            if health:
                self.store.save(dict(stage="connecting"))
            with self.store.path.open("rb") as reader:
                def release(delay):
                    if delay>=.5:
                        reader.close()
                        change()
                with patch("release_runtime.time.sleep",side_effect=release):
                    if health:
                        status.save(dict(stage="online"))
                    else:
                        conn.desk.ingest(event(timestamp=self.now))
        with patch.object(resident,"PRIVATE",self.root), \
                patch.object(resident,"load_source",return_value=(self.client,self.bot)), \
                patch("v14_magpie.BridgeAgent",return_value=Mock(side_effect=lambda s:s)), \
                patch.object(resident,"check_account"), patch.object(resident,"supervise",side_effect=run):
            with exclusive(self.root):
                asyncio.run(resident.worker(self.root,self.status))

    def test_pause_during_retry_stops_old_worker(self):
        with self.assertRaises(ValueError):
            self.exercise(lambda:(self.root/"disabled").touch())
        self.assertTrue(self.conn.desk.failed)
        self.assertIsNone(self.status.retry_guard)
        self.assertEqual(self.store.load()["seq"],0)

    def test_changed_settings_during_retry(self):
        with self.assertRaises(ValueError):
            self.exercise(lambda:self.filter.write_bytes(b"changed"))
        self.assertEqual(self.store.load()["seq"],0)

    def test_changed_policy_during_retry(self):
        with self.assertRaises(ValueError):
            self.exercise(lambda:self.policy.save(dict(self.config,recover=False)))
        self.assertEqual(self.store.load()["seq"],0)

    def test_other_pair_during_retry(self):
        with self.assertRaises(ValueError):
            self.exercise(lambda:self.identity.save(profile()))
        self.assertEqual(self.store.load()["seq"],0)

    def test_revoked_device_cannot_publish_online(self):
        with self.assertRaises(ValueError):
            self.exercise(lambda:self.identity.save(dict(self.record,revoked=True)),health=True)
        self.assertIsNone(self.status.retry_guard)
        self.assertEqual(self.status.load(),dict(stage="connecting"))

    def test_legitimate_token_rotation(self):
        self.exercise(lambda:self.identity.save(dict(self.record,access="fixture-new-access",saved=self.now)))
        self.assertEqual(self.store.load()["seq"],1)
        self.assertFalse(self.conn.desk.failed)

    def test_heartbeat_same_scope(self):
        self.exercise(lambda:None,health=True)
        self.assertIsNone(self.status.retry_guard)
        self.assertEqual(self.status.load(),dict(stage="online"))
