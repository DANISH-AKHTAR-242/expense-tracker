import io
import sqlite3
import unittest
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from estate_tracker.workbook import build_workbook
from estate_tracker import ledger


NS = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def sample():
    return {
        "workspace_id": 1, "project_id": 10, "start": "2026-01-01", "end": "2026-12-31",
        "workspaces": [{"id": 1, "name": "SECRET BUSINESS", "kind": "business"}],
        "projects": [{"id": 10, "name": "SECRET PROJECT", "workspace_id": 1},
                     {"id": 11, "name": "OTHER PROJECT", "workspace_id": 1}],
        "accounts": [{"id": 4, "workspace_id": 1, "name": "PRIVATE BANK 12345", "balance_paise": 999999999}],
        "events": [
            {"id": 1001, "project_id": 10, "kind": "customer_advance", "date": "2026-05-01",
             "amount_paise": 9000000, "cash_in_paise": 9000000, "cash_out_paise": 0,
             "account_id": 4, "party": "PRIVATE PARTY", "note": "PRIVATE NOTE", "reference": "PRIVATE REF"},
            {"id": 1002, "project_id": 10, "kind": "vendor_payment", "date": "2026-05-02",
             "amount_paise": 2500000, "cash_in_paise": 0, "cash_out_paise": 2500000, "related_id": 1003},
            {"id": 1003, "project_id": 11, "kind": "receipt", "date": "2026-05-02",
             "amount_paise": 777777777, "cash_in_paise": 777777777, "note": "OTHER SECRET"},
        ],
        "open_items": [{"id": 2001, "project_id": 10, "kind": "vendor_bill", "date": "2026-04-01",
                        "amount_paise": 6000000, "remaining_paise": 3500000,
                        "party": "PRIVATE PARTY", "reference": "PRIVATE REF", "status": "Open"},
                       {"id": 2002, "project_id": 11, "kind": "customer_bill", "date": "2026-04-01",
                        "amount_paise": 777777777, "remaining_paise": 777777777, "party": "OTHER SECRET"}],
        "summary": {"agreement_paise": 777777777, "uncollected_paise": 777777777},
    }


class WorkbookTests(unittest.TestCase):
    def archive(self, state):
        return ZipFile(io.BytesIO(build_workbook(state, "2026-12-11 09:30:00 IST")))

    def test_readable_headers_and_filters_cover_only_exported_rows(self):
        state = sample()
        state["events"][0]["kind"] = "card_payment"
        with self.archive(state) as z:
            for number, width, expected in [(1, 2, None), (2, 9, "A1:I3"), (3, 11, "A1:K2")]:
                sheet = ET.fromstring(z.read(f"xl/worksheets/sheet{number}.xml"))
                self.assertEqual(len(sheet.findall(".//x:col", NS)), width)
                self.assertEqual(sheet.find(".//x:pane", NS).get("state"), "frozen")
                self.assertEqual(sheet.find(".//x:c", NS).get("s"), "2")
                filters = [f.get("ref") for f in sheet.findall("x:autoFilter", NS)]
                self.assertEqual(filters, [expected] if expected else [])
            self.assertIn(b"Credit card payment", z.read("xl/worksheets/sheet2.xml"))
        state["events"] = state["open_items"] = []
        with self.archive(state) as z:
            for number in (2, 3):
                self.assertNotIn(b"autoFilter", z.read(f"xl/worksheets/sheet{number}.xml"))

    def test_project_scope_privacy_and_recomputed_cash(self):
        with self.archive(sample()) as z:
            all_content = b"\n".join(z.read(name) for name in z.namelist()).decode("utf-8")
            for secret in ("SECRET BUSINESS", "SECRET PROJECT", "OTHER PROJECT", "PRIVATE BANK", "PRIVATE PARTY",
                           "PRIVATE NOTE", "PRIVATE REF", "OTHER SECRET", "7777777.77", "1001", "1003"):
                self.assertNotIn(secret, all_content)
            self.assertIn("Party 1", all_content)
            summary = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
            values = [node.text for node in summary.findall(".//x:v", NS)]
            self.assertEqual(values[:3], ["90000.00", "25000.00", "65000.00"])
            self.assertIn("35000.00", values)
            self.assertNotIn("7777777.77", values)
            # A foreign related event must not be mapped into the workbook.
            transactions = z.read("xl/worksheets/sheet2.xml").decode()
            self.assertNotIn("Event 3", transactions)
            self.assertEqual(len(ET.fromstring(z.read("xl/workbook.xml")).findall(".//x:sheet", NS)), 3)
            self.assertFalse(any("externalLink" in name or "vba" in name.lower() for name in z.namelist()))

    def test_numeric_paise_and_literal_formula_like_content(self):
        state = sample()
        state["project_id"] = None
        state["workspaces"][0]["name"] = '=HYPERLINK("https://example.invalid", "click")'
        state["events"][0]["reference"] = "+1+1"
        state["events"][0]["amount_paise"] = 123456789
        with self.archive(state) as z:
            for name in z.namelist():
                if name.endswith(".xml") or name.endswith(".rels"):
                    ET.fromstring(z.read(name))
            summary = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
            self.assertFalse(summary.findall(".//x:f", NS))
            self.assertIn("=HYPERLINK", z.read("xl/worksheets/sheet1.xml").decode())
            transactions = ET.fromstring(z.read("xl/worksheets/sheet2.xml"))
            self.assertFalse(transactions.findall(".//x:f", NS))
            self.assertIn("1234567.89", [node.text for node in transactions.findall(".//x:v", NS)])
            self.assertIn("+1+1", z.read("xl/worksheets/sheet2.xml").decode())

    def test_verified_project_summary_and_invalid_scope(self):
        state = sample()
        state["events"] = [e for e in state["events"] if e["project_id"] == 10]
        state["open_items"] = [o for o in state["open_items"] if o["project_id"] == 10]
        state["summary"] = {"agreement_paise": 30000000, "uncollected_paise": 21000000}
        with self.archive(state) as z:
            summary = z.read("xl/worksheets/sheet1.xml").decode()
            self.assertIn("300000.00", summary)
            self.assertNotIn("210000.00", summary)
            self.assertIn("agreement attribution is not established", summary)
        state["project_id"] = 10000
        with self.assertRaises(ValueError):
            build_workbook(state, "2026-12-11 09:30:00 IST")
        state["project_id"] = 10
        state["start"] = "2026-02-30"
        with self.assertRaises(ValueError):
            build_workbook(state, "2026-12-11 09:30:00 IST")

    def test_contract_attribution_and_partner_reimbursement(self):
        state = sample()
        state["events"] = [e for e in state["events"] if e["project_id"] == 10]
        state["open_items"] = [o for o in state["open_items"] if o["project_id"] == 10]
        state["open_items"].append({"id": 3001, "project_id": 10, "kind": "partner_expense",
            "date": "2026-05-02", "amount_paise": 100001, "remaining_paise": 100001,
            "party": "SECRET PARTNER", "status": "Reimbursement"})
        state["summary"] = {"agreement_paise": 30000000, "contract_attribution_complete": True,
            "contract_collected_paise": 9000000, "uncollected_paise": 21000000}
        with self.archive(state) as z:
            summary = z.read("xl/worksheets/sheet1.xml").decode()
            self.assertIn("210000.00", summary)
            self.assertIn("90000.00", summary)
            self.assertIn("1000.01", summary)
            open_items = z.read("xl/worksheets/sheet3.xml").decode()
            self.assertIn("Partner-paid expense", open_items)
            self.assertIn("Reimbursement", open_items)
            self.assertNotIn("SECRET PARTNER", open_items)
        state["summary"].update({"contract_attribution_complete": False,
            "contract_collected_paise": None, "uncollected_paise": None,
            "contract_unattributed_paise": 12345})
        with self.archive(state) as z:
            summary = z.read("xl/worksheets/sheet1.xml").decode()
            self.assertNotIn("210000.00", summary)
            self.assertIn("Unavailable: agreement attribution is not established", summary)
            self.assertIn("123.45", summary)

    def test_workbook_from_real_ledger_snapshot(self):
        db = sqlite3.connect(':memory:', isolation_level=None)
        try:
            ledger.init(db)
            ws = ledger.create_workspace(db, {'name': 'PRIVATE BUSINESS', 'kind': 'business', 'start_date': '2026-01-01'})['id']
            project = ledger.create_project(db, {'workspace_id': ws, 'name': 'PRIVATE PROJECT'})['id']
            account = ledger.create_account(db, {'workspace_id': ws, 'name': 'PRIVATE ACCOUNT', 'kind': 'bank', 'opening_paise': 0, 'verified': True})['id']
            def post(kind, amount, key, **fields):
                return ledger.post_event(db, dict(workspace_id=ws, project_id=project, kind=kind, date='2026-04-01', amount_paise=amount, key=key, **fields))
            agreement = post('agreement', 30000000, 'agreement')
            post('customer_advance', 9000000, 'advance', account_id=account, party='PRIVATE CUSTOMER', agreement_id=agreement['id'])
            post('partner_expense', 100000, 'partner', party='PRIVATE PARTNER')
            snapshot = ledger.state(db, ws, project, start='2026-01-01', end='2026-12-31')
            self.assertTrue(snapshot['summary']['contract_attribution_complete'])
            with self.archive(snapshot) as z:
                xml = b'\n'.join(z.read(name) for name in z.namelist()).decode('utf-8')
                self.assertIn('210000.00', xml)
                self.assertIn('Partner-paid expense', xml)
                for private in ('PRIVATE BUSINESS', 'PRIVATE PROJECT', 'PRIVATE ACCOUNT', 'PRIVATE CUSTOMER', 'PRIVATE PARTNER'):
                    self.assertNotIn(private, xml)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
