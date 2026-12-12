"""Create the scoped Excel workbook described in docs/19-excel-workbook-specification.md.

The caller supplies a consistent, cutoff-aware snapshot. Project exports enforce a
second row-level boundary and use anonymous references, with no account details.
"""

from collections import defaultdict
from datetime import date
from io import BytesIO
import re
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile


def _text(value):
    value = str(value if value is not None else "")
    # XML 1.0 excludes control codes, unpaired surrogates and noncharacters.
    return "".join(c for c in value if c in "\t\n\r" or " " <= c <= "\ud7ff" or "\ue000" <= c <= "\ufffd" or "\U00010000" <= c <= "\U0010ffff")


def _money(paise):
    """A numeric cell's lexical value, created from integer paise without floats."""
    if isinstance(paise, bool) or not isinstance(paise, int):
        raise ValueError("Amounts must be integer paise")
    sign = "-" if paise < 0 else ""
    value = abs(paise)
    return f"{sign}{value // 100}.{value % 100:02d}"


def _date(value):
    value = str(value or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return ""
    try:
        return value if date.fromisoformat(value).isoformat() == value else ""
    except ValueError:
        return ""


def _col(number):
    name = ""
    while number:
        number, digit = divmod(number - 1, 26)
        name = chr(65 + digit) + name
    return name


def _sheet(rows, widths, *, summary=False):
    output = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
              '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
              '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
              'activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>',
              '<sheetFormatPr defaultRowHeight="19"/><cols>']
    for index, width in enumerate(widths, 1):
        output.append(f'<col min="{index}" max="{index}" width="{width}" customWidth="1"/>')
    output.append('</cols><sheetData>')
    for row_number, row in enumerate(rows, 1):
        heading = row_number == 1 or (summary and row_number == 8)
        height = ' ht="26" customHeight="1"' if heading else ''
        output.append(f'<row r="{row_number}"{height}>')
        for column, value in enumerate(row, 1):
            ref = f"{_col(column)}{row_number}"
            if isinstance(value, _Amount):
                output.append(f'<c r="{ref}" s="1" t="n"><v>{_money(value.paise)}</v></c>')
            else:
                # Inline strings, including formula-looking values, are never formulas.
                style = 2 if heading else 0
                output.append(f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{escape(_text(value))}</t></is></c>')
        output.append('</row>')
    output.append('</sheetData>')
    if not summary and len(rows[-1]) > 1:
        output.append(f'<autoFilter ref="A1:{_col(len(widths))}{len(rows)}"/>')
    output.append('</worksheet>')
    return "".join(output)


class _Amount:
    def __init__(self, paise):
        self.paise = paise


def _amount(row, key):
    value = row.get(key, 0)
    return "" if value is None else _Amount(value)


# Project labels are drawn only from this vocabulary, never arbitrary user text.
_KINDS = {
    "agreement": "Agreement", "customer_bill": "Customer bill", "vendor_bill": "Supplier bill",
    "supplier_bill": "Supplier bill", "income": "Receipt", "receipt": "Receipt",
    "expense": "Expense", "payment": "Payment", "customer_payment": "Customer payment",
    "vendor_payment": "Supplier payment", "customer_advance": "Customer advance",
    "vendor_advance": "Supplier prepayment", "supplier_advance": "Supplier prepayment",
    "opening_customer_bill": "Customer bill", "opening_vendor_bill": "Supplier bill",
    "opening_customer_advance": "Customer advance", "opening_vendor_advance": "Supplier prepayment",
    "advance": "Advance", "transfer": "Transfer", "refund": "Refund", "credit": "Credit",
    "reversal": "Reversal", "allocation": "Allocation", "loan": "Loan",
    "contribution": "Contribution", "withdrawal": "Withdrawal", "reimbursement": "Reimbursement",
    "owner_contribution": "Owner contribution", "owner_withdrawal": "Owner withdrawal",
    "partner_contribution": "Partner contribution", "partner_reimbursement": "Partner reimbursement",
    "partner_expense": "Partner-paid expense", "apply_advance": "Advance allocation",
    "customer_credit": "Customer credit", "vendor_credit": "Supplier credit",
    "loan_received": "Loan received", "loan_repayment": "Loan repayment", "loan_lent": "Loan lent",
    "loan_collection": "Loan repayment received", "card_payment": "Credit card payment",
    "investment_purchase": "Investment purchase", "investment_sale": "Investment sale",
    "investment": "Investment", "opening": "Opening", "receivable": "Customer amount due",
    "payable": "Supplier amount due", "unapplied": "Unapplied amount",
}


def _kind(value):
    return _KINDS.get(str(value or "").lower().replace("-", "_").replace(" ", "_"), "Other event")


def _timestamp(value):
    # Do not embed arbitrary caller text or metadata in a shareable report.
    value = str(value or "")
    return value if re.fullmatch(r"[0-9T :.+\-Z]{10,40}(?: UTC| IST)?", value) else "Not specified"


def build_workbook(state: dict, generated_at: str) -> bytes:
    """Return an .xlsx for a workspace or a strictly isolated project snapshot.

    The snapshot must have cutoff-aware open items and, for workspace reports,
    account balances and summary values calculated at the same cutoff. Project
    period cash totals are recalculated from scoped rows. Cumulative agreement
    values require the caller's already-scoped, cutoff-aware summary.
    """
    workspace_id = state.get("workspace_id")
    project_id = state.get("project_id")
    if workspace_id is None:
        raise ValueError("A workspace is required")
    project_mode = project_id is not None
    workspaces = [w for w in state.get("workspaces", []) if w.get("id") == workspace_id]
    if len(workspaces) != 1:
        raise ValueError("Unknown or ambiguous workspace")
    allowed_projects = {p.get("id") for p in state.get("projects", []) if p.get("workspace_id") == workspace_id}
    if project_mode and project_id not in allowed_projects:
        raise ValueError("Project is outside the workspace")
    start, end = _date(state.get("start")), _date(state.get("end"))
    if not start or not end or start > end:
        raise ValueError("A valid date range is required")

    def allowed(row):
        pid = row.get("project_id")
        if row.get("workspace_id") is not None and row.get("workspace_id") != workspace_id:
            return False
        if project_mode:
            return pid == project_id
        # Rows in this API are pre-scoped to the workspace; projects add a
        # defensive boundary. Unattributed workspace rows may have no project.
        return pid is None or pid in allowed_projects

    events = [e for e in state.get("events", []) if allowed(e) and start <= _date(e.get("date")) <= end]
    items = [o for o in state.get("open_items", []) if allowed(o) and _date(o.get("date")) <= end and _date(o.get("date")) and o.get("remaining_paise", 0) > 0]
    events.sort(key=lambda e: (str(e.get("date", "")), str(e.get("id", ""))))
    items.sort(key=lambda e: (str(e.get("date", "")), str(e.get("id", ""))))
    # References never reproduce database IDs in a project workbook. Links
    # resolve only to included events or open items, never foreign identifiers.
    references = {}
    for event in events:
        references.setdefault(str(event.get("id")), f"Event {len(references) + 1}")
    for item in items:
        references.setdefault(str(item.get("id")), f"Item {len(references) + 1}")
    parties = {}

    def party(value):
        if not value:
            return ""
        if not project_mode:
            return value
        key = str(value)
        if key not in parties:
            parties[key] = f"Party {len(parties) + 1}"
        return parties[key]

    def ref(value):
        if value is None or value == "":
            return ""
        return references.get(str(value), "") if project_mode else str(value)

    summary = [["Report", "Project report" if project_mode else "Business report"],
               ["Business", "Private project" if project_mode else workspaces[0].get("name", "")],
               ["From", start], ["Through", end], ["Generated", _timestamp(generated_at)],
               ["Currency", "INR"], ["Reporting note", "Cash movement is not profit. Open items reflect the selected cutoff."],
               ["Measure", "INR"]]
    if project_mode:
        cash_in = sum(e.get("cash_in_paise", 0) or 0 for e in events)
        cash_out = sum(e.get("cash_out_paise", 0) or 0 for e in events)
        summary.extend([["Cash received during period", _Amount(cash_in)],
                        ["Cash paid during period", _Amount(cash_out)],
                        ["Net cash movement during period", _Amount(cash_in - cash_out)]])
        all_rows = state.get("events", []) + state.get("open_items", [])
        if all(allowed(row) for row in all_rows):
            # The server must derive this cumulative summary using the same
            # validated project and cutoff, including pre-period activity.
            totals = state.get("summary", {})
            for label, key in [("Agreement value at cutoff", "agreement_paise")]:
                if key in totals:
                    summary.append([label, _amount(totals, key)])
            _contract_summary(summary, totals)
        # Do not trust aggregate fields supplied for a broader scope. Summarize
        # only the selected project's rows, without assuming earned profit.
        grouped = defaultdict(int)
        for item in items:
            grouped[_kind(item.get("kind"))] += item.get("remaining_paise", 0)
        summary.extend([[f"Open: {label}", _Amount(amount)] for label, amount in sorted(grouped.items())])
    else:
        totals = state.get("summary", {})
        labels = [("Cash received during period", "cash_in_paise"), ("Cash paid during period", "cash_out_paise"),
                  ("Net cash movement during period", "net_cash_paise"), ("Agreement value", "agreement_paise"),
                  ("Customer bills outstanding", "receivable_paise"), ("Supplier bills outstanding", "payable_paise"),
                  ("Customer advances held", "customer_advance_paise"), ("Supplier prepayments", "vendor_advance_paise"),
                  ("Partner reimbursements due", "partner_payable_paise")]
        summary.extend([[label, _amount(totals, key)] for label, key in labels])
        _contract_summary(summary, totals)
        for account in state.get("accounts", []):
            if account.get("workspace_id") == workspace_id:
                label = ("Card amount owed: " if account.get("kind") == "card" else "Account: ") + str(account.get("name", ""))
                if not account.get("verified", False):
                    label += " (unverified)"
                summary.append([label, _amount(account, "balance_paise")])

    transactions = [["Date", "Type", "Report reference", "Party", "Reference", "Related item", "Amount (INR)", "Cash in (INR)", "Cash out (INR)"]]
    for event in events:
        transactions.append([_date(event.get("date")), _kind(event.get("kind")) if project_mode else event.get("kind", ""),
            ref(event.get("id")), party(event.get("party")), "" if project_mode else event.get("reference", ""),
            ref(event.get("related_id")), _amount(event, "amount_paise"), _amount(event, "cash_in_paise"), _amount(event, "cash_out_paise")])
    if len(transactions) == 1:
        transactions.append(["No eligible transactions for this period."])

    open_rows = [["Type", "Report reference", "Party", "Reference", "Date", "Due date",
                  "Original (INR)", "Credits (INR)", "Applied or returned (INR)", "Remaining (INR)", "Status"]]
    for item in items:
        status = str(item.get("status", ""))
        if project_mode and status not in {"Upcoming", "Due today", "Overdue", "Due date unknown", "Advance", "Unapplied", "Open", "Reimbursement"}:
            status = "Open"
        open_rows.append([_kind(item.get("kind")) if project_mode else item.get("kind", ""), ref(item.get("id")),
            party(item.get("party")), "" if project_mode else item.get("reference", ""), _date(item.get("date")),
            _date(item.get("due_date")), _amount(item, "amount_paise"), _amount(item, "credit_paise"),
            _amount(item, "applied_paise"), _amount(item, "remaining_paise"), status])
    if len(open_rows) == 1:
        open_rows.append(["No eligible open items at the cutoff."])

    content_types = '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>' + ''.join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(1, 4)) + '</Types>'
    root_rels = '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    workbook = '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Summary" sheetId="1" r:id="rId1"/><sheet name="Transactions" sheetId="2" r:id="rId2"/><sheet name="Open Items" sheetId="3" r:id="rId3"/></sheets></workbook>'
    book_rels = '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + ''.join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1, 4)) + '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>'
    styles = """<?xml version="1.0" encoding="UTF-8"?>
    <styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
      <fonts count="2">
        <font><sz val="11"/><color rgb="FF172E29"/><name val="Calibri"/></font>
        <font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>
      </fonts>
      <fills count="3">
        <fill><patternFill patternType="none"/></fill>
        <fill><patternFill patternType="gray125"/></fill>
        <fill><patternFill patternType="solid"><fgColor rgb="FF164C3E"/></patternFill></fill>
      </fills>
      <borders count="1"><border/></borders>
      <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
      <cellXfs count="3">
        <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">
          <alignment vertical="center" wrapText="1"/>
        </xf>
        <xf numFmtId="4" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyAlignment="1">
          <alignment vertical="center"/>
        </xf>
        <xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1">
          <alignment vertical="center"/>
        </xf>
      </cellXfs>
      <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
    </styleSheet>"""
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, data in {"[Content_Types].xml": content_types, "_rels/.rels": root_rels,
                "xl/workbook.xml": workbook, "xl/_rels/workbook.xml.rels": book_rels,
                "xl/styles.xml": styles,
                "xl/worksheets/sheet1.xml": _sheet(summary, [42, 72], summary=True),
                "xl/worksheets/sheet2.xml": _sheet(transactions, [16, 32, 23, 26, 23, 19, 24, 24, 24]),
                "xl/worksheets/sheet3.xml": _sheet(open_rows, [32, 23, 26, 23, 16, 16, 24, 24, 28, 24, 24])}.items():
            archive.writestr(name, data.encode("utf-8"))
    return output.getvalue()


def _contract_summary(rows, totals):
    """Never present guessed agreement attribution as a completed figure."""
    collected = totals.get("contract_collected_paise")
    uncollected = totals.get("uncollected_paise")
    if totals.get("contract_attribution_complete") is True and collected is not None and uncollected is not None:
        rows.append(["Contract collected at cutoff", _Amount(collected)])
        rows.append(["Agreement uncollected at cutoff", _Amount(uncollected)])
    else:
        rows.append(["Contract collected and uncollected", "Unavailable: agreement attribution is not established"])
        if totals.get("contract_attributed_known_paise") is not None:
            rows.append(["Known attributed receipts", _amount(totals, "contract_attributed_known_paise")])
        if totals.get("contract_unattributed_paise") is not None:
            rows.append(["Unattributed receipts", _amount(totals, "contract_unattributed_paise")])
