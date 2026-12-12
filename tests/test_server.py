import http.client
import io
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from urllib.parse import urlencode
from xml.etree import ElementTree

from estate_tracker.server import TrackerServer, verified_backup


class TrackerIntegrationTests(unittest.TestCase):
    password = "fictional-test-passphrase"

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name)
        self.server = self.start_server(self.folder / "tracker.sqlite3")
        self.cookie = None
        self.csrf = None

    def start_server(self, path):
        server = TrackerServer(path, 0)
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join, 3)
        self.addCleanup(server.shutdown)
        return server

    def request(self, verb, path, data=None, *, headers=None, session=True):
        options = dict(headers or {})
        content = None
        if data is not None:
            content = json.dumps(data)
            options.setdefault("Content-Type", "application/json")
        if session and self.cookie:
            options.setdefault("Cookie", self.cookie)
        if session and self.csrf:
            options.setdefault("X-CSRF-Token", self.csrf)
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            client.request(verb, path, body=content, headers=options)
            response = client.getresponse()
            received = response.read()
            if response.getheader("Content-Type", "").startswith("application/json"):
                received = json.loads(received)
            return response.status, response.headers, received
        finally:
            client.close()

    def owner(self, route="/api/setup"):
        status, headers, data = self.request("POST", route, {"password": self.password})
        self.assertEqual(status, 200, data)
        self.cookie = headers["Set-Cookie"].partition(";")[0]
        self.csrf = data["csrf"]
        return headers

    def post(self, route, **data):
        status, _, result = self.request("POST", "/api/" + route, data)
        self.assertEqual(status, 201, result)
        return result

    def state(self, **params):
        status, _, data = self.request("GET", "/api/state?" + urlencode(params))
        self.assertEqual(status, 200, data)
        return data

    def test_owner_session_scope_and_write_protection(self):
        self.assertEqual(self.request("GET", "/api/state")[0], 401)
        self.assertEqual(self.request("GET", "/api/backup")[0], 401)
        alice = self.owner()
        self.assertIn("HttpOnly", alice["Set-Cookie"])
        self.assertIn("SameSite=Strict", alice["Set-Cookie"])
        record = {"name": "Fixture", "kind": "business", "start_date": "2025-05-01"}
        self.assertEqual(self.request("POST", "/api/workspaces", record,
                                      headers={"X-CSRF-Token": "invalid"})[0], 403)
        self.assertEqual(self.request("GET", "/api/state", headers={"Origin": "https://example.invalid"})[0], 403)
        self.assertEqual(self.request("GET", "/api/state", headers={"Host": "example.invalid"})[0], 403)
        self.assertEqual(self.request("GET", "/tracker.sqlite3")[0], 404)
        self.assertEqual(self.request("POST", "/api/setup", {"password": self.password})[0], 409)
        self.assertEqual(len(self.state()["workspaces"]), 0)
        self.post("workspaces", **record)
        self.assertEqual(self.request("POST", "/api/logout")[0], 200)
        self.assertEqual(self.request("GET", "/api/state")[0], 401)
        self.owner("/api/login")
        self.assertEqual(len(self.state()["workspaces"]), 1)

    def test_project_export_and_verified_restore(self):
        self.owner()
        workspace = self.post("workspaces", name="Private Business Fixture", kind="business", start_date="2025-05-01")["id"]
        personal = self.post("workspaces", name="Private Personal Fixture", kind="personal", start_date="2025-05-01")["id"]
        project = self.post("projects", workspace_id=workspace, name="Garden Fixture", property="")["id"]
        other = self.post("projects", workspace_id=workspace, name="Unrelated Project Fixture", property="")["id"]
        account = self.post("accounts", workspace_id=workspace, name="Shared Bank Fixture",
                            kind="bank", opening_paise=10000000, verified=True)["id"]

        def event(kind, amount, key, date="2025-05-02", **other_fields):
            fields = dict(workspace_id=workspace, project_id=project, kind=kind,
                          amount_paise=amount, key=key, date=date)
            fields.update(other_fields)
            return self.post("events", **fields)

        agreement = event("agreement", 30000000, "agreement")["id"]
        advance = event("customer_advance", 9000000, "advance", account_id=account,
                        agreement_id=agreement, party="Customer Private Fixture")["id"]
        bill = event("vendor_bill", 6000000, "bill", party="Supplier Private Fixture")["id"]
        event("vendor_payment", 2500000, "payment", account_id=account, related_id=bill)
        event("vendor_payment", 2500000, "payment", account_id=account, related_id=bill)
        event("receipt", 9900, "other", project_id=other, account_id=account, note="Private Project Note")
        params = dict(workspace_id=workspace, project_id=project, start="2025-05-01", end="2025-05-09")
        before = self.state(**params)
        self.assertEqual(before["summary"]["net_cash_paise"], 6500000)
        self.assertEqual(before["summary"]["payable_paise"], 3500000)
        self.assertEqual(before["summary"]["customer_advance_paise"], 9000000)
        self.assertEqual(before["summary"]["uncollected_paise"], 21000000)

        status, headers, data = self.request("GET", "/api/export?" + urlencode(params))
        self.assertEqual(status, 200, data)
        self.assertIn(".xlsx", headers["Content-Disposition"])
        with zipfile.ZipFile(io.BytesIO(data)) as workbook:
            self.assertIsNone(workbook.testzip())
            parts = [workbook.read(name) for name in workbook.namelist()]
            for part in parts:
                ElementTree.fromstring(part)
            package = b"\n".join(parts)
            for private in ("Shared Bank Fixture", "Private Business Fixture", "Unrelated Project Fixture",
                            "Private Personal Fixture", "Customer Private Fixture", "Supplier Private Fixture",
                            "Private Project Note"):
                self.assertNotIn(private.encode(), package)
            self.assertIn(b">210000", workbook.read("xl/worksheets/sheet1.xml"))
            self.assertIn(b">65000", workbook.read("xl/worksheets/sheet1.xml"))
        self.assertEqual(self.request("GET", "/api/export?" + urlencode(
            dict(params, workspace_id=personal)
        ))[0], 400)

        customer_bill = event("customer_bill", 30000000, "customer-bill", date="2025-05-10",
                              agreement_id=agreement, party="Customer Private Fixture")["id"]
        event("apply_advance", 9000000, "apply", date="2025-05-10", advance_id=advance, related_id=customer_bill)
        event("customer_payment", 21000000, "collect", date="2025-05-11", account_id=account, related_id=customer_bill)
        event("vendor_payment", 3500000, "settle", date="2025-05-11", account_id=account, related_id=bill)
        closed = self.state(**dict(params, end="2025-05-12"))
        self.assertEqual(closed["summary"]["net_cash_paise"], 24000000)
        self.assertEqual(closed["summary"]["uncollected_paise"], 0)
        self.assertEqual(closed["open_items"], [])
        self.assertEqual(self.state(**params)["summary"], before["summary"])

        status, _, data = self.request("GET", "/api/backup")
        self.assertEqual(status, 200)
        downloaded = self.folder / "downloaded.sqlite3"
        downloaded.write_bytes(data)
        restored = self.folder / "restored.sqlite3"
        verified_backup(downloaded, restored)
        with self.assertRaisesRegex(ValueError, "already exists"):
            verified_backup(downloaded, restored)
        self.server = self.start_server(restored)
        self.cookie = self.csrf = None
        self.owner("/api/login")
        self.assertEqual(self.state(**dict(params, end="2025-05-12"))["summary"], closed["summary"])


if __name__ == "__main__":
    unittest.main()
