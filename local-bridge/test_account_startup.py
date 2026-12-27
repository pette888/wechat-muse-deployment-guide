"""Synthetic startup only. Stop before creating a connector, reading files or starting the tray."""
import asyncio
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import live
from alpha_client import AlphaError
from test_release6 import profile
import v13_local as local
import v13_resident as resident


class Ready(Exception):
    """Test boundary at which a verified account would be used."""


class Startup(unittest.TestCase):
    def test_resident_empty_then_recheck(self):
        cases = [([dict(id="another"),dict(id="original")],Ready),
                 ([dict(id="another")],ValueError),
                 (AlphaError("HTTP_401"),ValueError), (AlphaError("HTTP_403"),ValueError),
                 (AlphaError("ACCOUNT_MISMATCH"),ValueError), ("owner",ValueError),
                 ("revoked",ValueError)]
        for result, expected in cases:
            with self.subTest(result=result):
                status, scope, client = Mock(), Mock(), Mock(account="original")
                client.accounts.side_effect = [[],[],result]
                record, bot = profile(), local.fingerprint("bot")
                policy = local.policy(record,client,bot,["room"],False,1)
                scope.check.side_effect = [True,True,ValueError("paused") if result=="revoked" else True]
                listener = [None,None,AlphaError("OWNER") if result=="owner" else None]
                with patch.object(resident,"Sealed") as sealed, patch.object(resident,"Scope",return_value=scope), \
                     patch.object(resident,"load_source",return_value=(client,bot)), \
                     patch.object(local,"check_owner",side_effect=listener), \
                     patch.object(resident.asyncio,"sleep") as sleep, \
                     patch.object(resident,"make",side_effect=Ready) as make:
                    sealed.return_value.load.side_effect = [record,policy]
                    with self.assertRaises(expected):
                        asyncio.run(resident.worker(Path("synthetic"),status))
                self.assertEqual([c.args[0] for c in sleep.await_args_list],[2,4])
                self.assertEqual([c.args[0]["stage"] for c in status.save.call_args_list],["waiting_alpha"]*2)
                self.assertEqual(client.account,"original")
                self.assertEqual(client.accounts.call_count,2 if result in ("owner","revoked") else 3)
                if expected is Ready:
                    self.assertIs(make.call_args.args[0],client)
                else:
                    make.assert_not_called()

    def test_tray_empty_is_distinct_from_denial_and_wrong_account(self):
        for rows, expected in [([],"ACCOUNT_PENDING"),([dict(id="another")],"ACCOUNT_REQUIRED"),
                               (AlphaError("HTTP_401"),"HTTP_401"),(AlphaError("HTTP_403"),"HTTP_403"),
                               ("owner","OWNER"),([dict(id="original")],None)]:
            client = Mock(account="")
            client.accounts.side_effect = [rows]
            settings = json.dumps(dict(key="synthetic",mode="serve",account="original"))
            with self.subTest(rows=rows), patch.object(live,"Alpha",return_value=client), \
                 patch.object(live,"check_owner",side_effect=AlphaError("OWNER") if rows=="owner" else None), \
                 patch.object(live.sys,"stdin",StringIO(settings)), patch.object(Path,"mkdir",side_effect=Ready):
                if expected:
                    with self.assertRaisesRegex(AlphaError,"^"+expected+"$"):
                        live.main()
                    self.assertEqual(client.account,"")
                else:
                    with self.assertRaises(Ready):
                        live.main()
                    self.assertEqual(client.account,"original")
                if rows=="owner":
                    client.accounts.assert_not_called()

    def test_manual_account_picker_still_allows_empty_results(self):
        with patch.object(live,"Alpha") as factory, patch.object(live,"check_owner"), \
             patch.object(live.sys,"stdin",StringIO('{"key":"synthetic","mode":"check"}')), \
             patch.object(live,"emit") as emit:
            factory.return_value.accounts.return_value = []
            live.main()
            emit.assert_called_once_with("accounts",accounts=[])
