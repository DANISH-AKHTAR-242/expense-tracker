"""Opt-in tests against fresh PostgreSQL instances, isolated from live records."""

import os
import socket
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import test_server

from estate_tracker import ledger
from estate_tracker.local_postgres import ensure_local_postgres, stop_local_postgres
from estate_tracker.postgres_storage import migrate_sqlite
from estate_tracker.server import connect, initialize, password_digest, verified_backup


@unittest.skipUnless(os.environ.get("TRACKER_TEST_POSTGRES") == "1", "enable local PostgreSQL tests with TRACKER_TEST_POSTGRES=1")
class PostgresIntegrationTests(test_server.TrackerIntegrationTests):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="tracker-postgres-test-")
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name)
        root = self.folder / "postgresql"
        self.addCleanup(stop_local_postgres, root)
        with socket.socket() as candidate:
            candidate.bind(("127.0.0.1", 0))
            port = candidate.getsockname()[1]
        self.database = ensure_local_postgres(root, port=port)
        self.server = self.start_server(self.database)
        self.cookie = None
        self.csrf = None

    def test_migration_ids_exact_balances_and_concurrent_payments(self):
        source = self.folder / "legacy.sqlite3"
        initialize(source)
        opening = 9_000_000_000_000_000
        with closing(connect(source)) as db:
            salt = b"test-owner-fixture"
            db.execute("INSERT INTO local_owner VALUES (1, ?, ?)", (salt, password_digest(self.password, salt)))
            workspace = ledger.create_workspace(db, {
                "name": "Legacy Fixture", "kind": "business", "start_date": "2025-01-01",
            })["id"]
            account = ledger.create_account(db, {
                "workspace_id": workspace, "name": "Fixture Bank", "kind": "bank",
                "opening_paise": opening, "verified": True,
            })["id"]
            bill = ledger.post_event(db, {
                "workspace_id": workspace, "kind": "vendor_bill", "key": "legacy-bill",
                "amount_paise": 10_000, "date": "2025-01-02", "party": "Fixture Supplier",
            })["id"]

        self.assertTrue(migrate_sqlite(self.database, source))
        self.assertFalse(migrate_sqlite(self.database, source))
        with self.assertRaisesRegex(ValueError, "empty PostgreSQL"):
            migrate_sqlite(self.database, source, explicit=True)

        self.owner("/api/login")
        new_workspace = self.post("workspaces", name="New Fixture", kind="business", start_date="2025-01-01")
        self.assertGreater(new_workspace["id"], workspace)

        def pay(key):
            return self.request("POST", "/api/events", {
                "workspace_id": workspace, "account_id": account, "related_id": bill,
                "kind": "vendor_payment", "key": key, "amount_paise": 7_000, "date": "2025-01-03",
            })[0]

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertCountEqual(workers.map(pay, ("payment-a", "payment-b")), [201, 400])

        params = {"workspace_id": workspace, "start": "2025-01-01", "end": "2025-01-04"}
        state = self.state(**params)
        self.assertEqual(state["summary"]["payable_paise"], 3_000)
        self.assertEqual(state["accounts"][0]["balance_paise"], opening - 7_000)

        status, _, content = self.request("GET", "/api/backup")
        self.assertEqual(status, 200)
        backup = self.folder / "download.sqlite3"
        backup.write_bytes(content)
        restored = self.folder / "restored.sqlite3"
        verified_backup(backup, restored)
        with closing(connect(restored)) as copy:
            self.assertEqual(state, ledger.state(copy, **params))
