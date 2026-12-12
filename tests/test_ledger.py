import sqlite3
import unittest

from estate_tracker import ledger


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:', isolation_level=None)
        ledger.init(self.db)
        self.ws = ledger.create_workspace(self.db, {'name':'Landscaping','kind':'business','start_date':'2026-01-01'})['id']
        self.other = ledger.create_workspace(self.db, {'name':'Other','kind':'business','start_date':'2026-01-01'})['id']
        self.project = ledger.create_project(self.db, {'workspace_id':self.ws,'name':'Garden','property':''})['id']
        self.bank = ledger.create_account(self.db, {'workspace_id':self.ws,'name':'Bank','kind':'bank','opening_paise':10000000,'verified':True})['id']
        self.cash = ledger.create_account(self.db, {'workspace_id':self.ws,'name':'Cash','kind':'cash','opening_paise':0,'verified':True})['id']
        self.card = ledger.create_account(self.db, {'workspace_id':self.ws,'name':'Card','kind':'card','opening_paise':2000000,'verified':True})['id']

    def tearDown(self):
        self.db.close()

    def test_future_workspace_can_open_without_an_invalid_default_range(self):
        future = ledger.create_workspace(self.db, {
            'name': 'Future project', 'kind': 'business', 'start_date': '2099-06-01',
        })
        snapshot = ledger.state(self.db, future['id'])
        self.assertEqual((snapshot['start'], snapshot['end']), ('2099-06-01', '2099-06-01'))
        self.assertEqual(snapshot['summary']['net_cash_paise'], 0)
        with self.assertRaises(ledger.LedgerError):
            ledger.state(self.db, future['id'], end='2099-05-31')

    def post(self, kind, amount, key, **kwargs):
        data = dict(workspace_id=self.ws,project_id=self.project,kind=kind,date='2026-04-01',amount_paise=amount,key=key)
        data.update(kwargs)
        if kind == 'reversal':
            data.setdefault('note','Correction')
        return ledger.post_event(self.db,data)

    def snap(self, **kwargs):
        return ledger.state(self.db,self.ws,self.project,start='2026-01-01',end=kwargs.get('end','2026-12-31'))

    def test_agreement_advance_supplier_partial_and_duplicate(self):
        agreement = self.post('agreement',30000000,'agreement')
        self.post('customer_advance',9000000,'advance',account_id=self.bank,party='Customer',agreement_id=agreement['id'])
        bill = self.post('vendor_bill',6000000,'bill',party='Supplier',due_date='2026-05-01')
        paid = self.post('vendor_payment',2500000,'payment',account_id=self.bank,related_id=bill['id'])
        repeat = self.post('vendor_payment',2500000,'payment',account_id=self.bank,related_id=bill['id'])
        self.assertEqual(paid['id'],repeat['id'])
        snap = self.snap()
        self.assertEqual(snap['summary']['cash_in_paise'],9000000)
        self.assertEqual(snap['summary']['cash_out_paise'],2500000)
        self.assertEqual(snap['summary']['net_cash_paise'],6500000)
        self.assertEqual(snap['summary']['uncollected_paise'],21000000)
        self.assertEqual(snap['summary']['payable_paise'],3500000)
        self.assertEqual(snap['summary']['customer_advance_paise'],9000000)
        self.assertTrue(snap['summary']['contract_attribution_complete'])
        self.assertEqual(self.db.execute('SELECT COALESCE(SUM(signed_paise),0) FROM postings').fetchone()[0],0)
        with self.assertRaises(ledger.LedgerError):
            self.post('vendor_payment',2500001,'payment',account_id=self.bank,related_id=bill['id'])
        with self.assertRaises(ledger.LedgerError):
            self.post('vendor_payment',3500001,'overpayment',account_id=self.bank,related_id=bill['id'])

    def test_opening_due_and_asof_allocation(self):
        bill = self.post('opening_vendor_bill',3500000,'opening',date='2026-01-01',party='Vendor')
        self.post('vendor_payment',1000000,'paid',date='2026-02-01',account_id=self.bank,related_id=bill['id'])
        before = self.snap(end='2026-01-31')
        after = self.snap(end='2026-02-01')
        self.assertEqual(before['summary']['payable_paise'],3500000)
        self.assertEqual(after['summary']['payable_paise'],2500000)
        self.assertEqual(after['summary']['cash_out_paise'],1000000)

    def test_transfer_card_and_reversal(self):
        entry = self.post('transfer',2000000,'move',account_id=self.bank,target_account_id=self.cash)
        self.post('card_payment',1200000,'card',account_id=self.bank,target_account_id=self.card)
        snap = self.snap()
        accounts = {a['name']:a['balance_paise'] for a in snap['accounts']}
        self.assertEqual(accounts,{'Bank':6800000,'Cash':2000000,'Card':800000})
        self.assertEqual(snap['summary']['net_cash_paise'],-1200000)
        self.post('reversal',2000000,'reverse',related_id=entry['id'])
        accounts = {a['name']:a['balance_paise'] for a in self.snap()['accounts']}
        self.assertEqual(accounts,{'Bank':8800000,'Cash':0,'Card':800000})

    def test_advance_allocation_and_refund(self):
        advance = self.post('customer_advance',9000000,'advance',account_id=self.bank,party='Customer')
        bill = self.post('customer_bill',6000000,'bill',party='Customer')
        self.post('apply_advance',6000000,'apply',related_id=bill['id'],advance_id=advance['id'])
        snap = self.snap()
        self.assertEqual(snap['summary']['receivable_paise'],0)
        self.assertEqual(snap['summary']['customer_advance_paise'],3000000)
        self.post('refund',1000000,'refund',account_id=self.bank,related_id=advance['id'])
        self.assertEqual(self.snap()['summary']['customer_advance_paise'],2000000)
        with self.assertRaises(ledger.LedgerError):
            self.post('refund',2000001,'too-much',account_id=self.bank,related_id=advance['id'])

    def test_wrong_workspace_project_and_dates_rejected_atomically(self):
        other_account = ledger.create_account(self.db, {'workspace_id':self.other,'name':'Private','kind':'bank','opening_paise':0,'verified':True})['id']
        with self.assertRaises(ledger.LedgerError):
            self.post('expense',100,'private',account_id=other_account)
        with self.assertRaises(ledger.LedgerError):
            self.post('agreement',100,'bad-date',date='2026-02-30')
        bill = self.post('customer_bill',10000,'bill',party='Customer',date='2026-04-10')
        with self.assertRaises(ledger.LedgerError):
            self.post('customer_payment',100,'before',related_id=bill['id'],account_id=self.bank,date='2026-04-09')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM events WHERE event_key IN (?,?)',('private','before')).fetchone()[0],0)

    def test_reversal_requires_dependent_reversal_first(self):
        bill = self.post('vendor_bill',50000,'bill',party='Vendor')
        payment = self.post('vendor_payment',20000,'pay',related_id=bill['id'],account_id=self.bank)
        with self.assertRaises(ledger.LedgerError):
            self.post('reversal',50000,'reverse-bill',related_id=bill['id'])
        self.post('reversal',20000,'reverse-pay',related_id=payment['id'])
        self.post('reversal',50000,'reverse-bill',related_id=bill['id'])
        self.assertEqual(self.snap()['summary']['payable_paise'],0)

    def test_contract_attribution_and_mismatched_advance(self):
        agreement = self.post('agreement',100000,'agreement')
        linked = self.post('customer_advance',20000,'advance',account_id=self.bank,party='Customer',agreement_id=agreement['id'])
        self.post('receipt',5000,'unattributed',account_id=self.bank)
        snap = self.snap()
        self.assertIsNone(snap['summary']['uncollected_paise'])
        self.assertEqual(snap['summary']['contract_unattributed_paise'],5000)
        self.assertFalse(snap['summary']['contract_attribution_complete'])
        bill = self.post('customer_bill',30000,'bill',party='Customer')
        with self.assertRaises(ledger.LedgerError):
            self.post('apply_advance',20000,'apply',related_id=bill['id'],advance_id=linked['id'])
        with self.assertRaises(ledger.LedgerError):
            self.post('reversal',100000,'reverse-agreement',related_id=agreement['id'])

    def test_partner_expense_and_partial_reimbursement(self):
        item = self.post('partner_expense',1000000,'partner-cost',party='Partner')
        snap = self.snap()
        self.assertEqual(snap['summary']['cash_out_paise'],0)
        self.assertEqual(snap['summary']['partner_payable_paise'],1000000)
        self.post('partner_reimbursement',600000,'refund-partner',account_id=self.bank,related_id=item['id'])
        snap = self.snap()
        self.assertEqual(snap['summary']['partner_payable_paise'],400000)
        self.assertEqual(snap['summary']['cash_out_paise'],600000)
        with self.assertRaises(ledger.LedgerError):
            self.post('partner_reimbursement',400001,'too-much',account_id=self.bank,related_id=item['id'])

    def test_selection_lists_include_prior_events(self):
        agreement = self.post('agreement',100000,'agreement',date='2026-02-01')
        snapshot = ledger.state(self.db,self.ws,self.project,start='2026-04-01',end='2026-12-31')
        self.assertEqual(snapshot['events'],[])
        self.assertIn(agreement['id'],[row['id'] for row in snapshot['agreements']])
        self.assertIn(agreement['id'],[row['id'] for row in snapshot['reversible_events']])

    def test_card_overpayment_rejected(self):
        with self.assertRaises(ledger.LedgerError):
            self.post('card_payment',2000001,'too-much',account_id=self.bank,target_account_id=self.card)

    def test_agreement_overcollection_does_not_hide_another_agreement(self):
        first = self.post('agreement',100000,'first')
        self.post('agreement',100000,'second')
        self.post('customer_advance',150000,'receipt',account_id=self.bank,party='Customer',agreement_id=first['id'])
        summary = self.snap()['summary']
        self.assertEqual(summary['uncollected_paise'],100000)
        self.assertEqual(summary['contract_excess_paise'],50000)
        self.assertEqual(summary['contract_collected_paise'],150000)

    def test_reversal_cannot_predate_dependent_reversal(self):
        bill = self.post('vendor_bill',50000,'bill',party='Vendor')
        payment = self.post('vendor_payment',20000,'pay',related_id=bill['id'],account_id=self.bank)
        self.post('reversal',20000,'reverse-pay',related_id=payment['id'],date='2026-04-03')
        with self.assertRaises(ledger.LedgerError):
            self.post('reversal',50000,'reverse-bill',related_id=bill['id'],date='2026-04-02')

    def test_financing_principal_interest_and_repayment_limit(self):
        self.post('loan_received',50000,'loan',account_id=self.bank)
        self.post('loan_repayment',20000,'repayment',account_id=self.bank,interest_paise=5000)
        balances = self.db.execute("""SELECT ledger_account, SUM(signed_paise) n FROM postings
            WHERE ledger_account IN ('loan_payable','interest_pending_classification') GROUP BY ledger_account""").fetchall()
        self.assertEqual({r['ledger_account']:r['n'] for r in balances},
                         {'loan_payable':-35000,'interest_pending_classification':5000})
        with self.assertRaises(ledger.LedgerError):
            self.post('loan_repayment',35001,'overpay',account_id=self.bank)

    def test_opening_customer_advance_is_historic_collection_not_new_cash(self):
        agreement = self.post('agreement',30000000,'opening-agreement',date='2026-01-01')
        opening = self.post('opening_customer_advance',9000000,'opening-advance',date='2026-01-01',
                            party='Customer',agreement_id=agreement['id'])
        self.post('refund',1000000,'refund-opening',date='2026-02-01',account_id=self.bank,related_id=opening['id'])
        snap = self.snap()
        self.assertEqual(snap['summary']['cash_in_paise'],0)
        self.assertEqual(snap['summary']['cash_out_paise'],1000000)
        self.assertEqual(snap['summary']['contract_attributed_known_paise'],8000000)
        self.assertEqual(snap['summary']['customer_advance_paise'],8000000)
        self.assertFalse(snap['summary']['contract_attribution_complete'])
        self.assertIsNone(snap['summary']['contract_collected_paise'])
        self.assertIsNone(snap['summary']['uncollected_paise'])

    def test_vendor_advance_cannot_be_misclassified_as_customer_refund(self):
        advance = self.post('vendor_advance',100000,'vendor-advance',account_id=self.bank,party='Vendor')
        with self.assertRaises(ledger.LedgerError):
            self.post('refund',50000,'vendor-refund',account_id=self.bank,related_id=advance['id'])
        self.assertEqual(self.snap()['summary']['vendor_advance_paise'],100000)

    def test_open_item_breakdown_at_cutoff_including_credit_reversal(self):
        bill = self.post('customer_bill',8000000,'bill',party='Customer')
        self.post('customer_payment',3000000,'pay',account_id=self.bank,related_id=bill['id'])
        credit = self.post('customer_credit',500000,'credit',related_id=bill['id'])
        self.post('reversal',500000,'undo-credit',related_id=credit['id'],date='2026-04-03')
        before = self.snap(end='2026-04-02')['open_items'][0]
        after = self.snap(end='2026-04-03')['open_items'][0]
        self.assertEqual((before['applied_paise'],before['credit_paise'],before['remaining_paise']),
                         (3000000,500000,4500000))
        self.assertEqual((after['applied_paise'],after['credit_paise'],after['remaining_paise']),
                         (3000000,0,5000000))


if __name__ == '__main__':
    unittest.main()
