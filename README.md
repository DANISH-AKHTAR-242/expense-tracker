# Business Expense Tracker

A local application for one owner to track business and personal records, project activity, open bills, and Excel snapshots.

## Start

On this computer, double-click **Start Tracker.cmd** or run the command below from the project folder. The tracker starts its PostgreSQL database when needed.

```powershell
python -m estate_tracker
```

Keep the terminal window open. If the browser does not open automatically, go to [http://127.0.0.1:8765](http://127.0.0.1:8765). Use your existing tracker password if an owner account was carried over. If you see **Create your password**, choose a local application password of at least 12 characters.

The live database is `business_expense_tracker` at `127.0.0.1:5433`. Its data files are stored under `%LOCALAPPDATA%\BusinessExpenseTracker\postgresql\data`. On first launch, the tracker checks for `%LOCALAPPDATA%\BusinessExpenseTracker\tracker.sqlite3`, verifies and imports its existing records into PostgreSQL, and leaves the SQLite file in place. New entries use PostgreSQL.

Closing the terminal stops the web app. To also stop its database, run `python -m estate_tracker --stop-postgres`. The next launch will start it again. On another Windows computer, install Python 3.11 and PostgreSQL 18, then run `python -m pip install -r requirements.txt` from the project folder before starting the app.

## Set up and record activity

1. In **Accounts & setup**, create a workspace for a business, or a separate personal workspace. Enter the date from which its records are tracked.
2. Select the workspace, add any projects and actual cash, bank, card or stored-value accounts, and enter their opening amounts. Mark amounts as verified only when you have checked them. UPI uses its linked account.
3. In **Record activity**, check the workspace and project, then choose an activity type. A new form starts on **Expense paid**. Amounts accept plain rupees or grouped values such as ₹1,25,000.50. Link customer receipts to an agreement where applicable. Opening items use the workspace start date.
4. For an existing bill, go to **Activity → Open items**. Choose **Pay**, **Collect**, or **Apply advance** where available. Check the linked project and bill, enter a partial amount or choose **Use full amount**, then save. Use **Reimburse** on a partner-paid project expense. Each shortcut opens a form for review.
5. In **Overview**, review cash movement and overdue bills. The workspace view includes account balances. A project view shows only its own activity and commitments. Cash movement and profit are different measures. Uncollected amounts can include future milestones, and incomplete agreement history can leave collection totals unavailable.
6. Search **Activity** by party, reference, account, project or notes. Expand a transaction to inspect links and start a reversal. Saving outside the current date range expands it to include the entry.
7. In **Reports & backup**, select a business or project and apply any custom dates. Review the scope and counts before downloading. Activity searches only filter the on-screen list. Excel includes all eligible records for the applied dates and scope. Project workbooks use anonymous party labels and omit account details, original references and private notes. Review any file before sharing it.

The first release records agreements, advances, bills, payments, transfers, refunds of available customer advances, partner movements, corrections by reversal, and opening items. Chargebacks, other refunds, formal period locking and automated loan schedules need further design. Confirm each business and project, account ownership, and actual starting balances before recording live activity. Project profit, statutory reporting, payroll, inventory, direct partner accounts and bank integrations are later candidates.

## Backup and restore

In **Reports & backup**, download a backup after making changes and keep a protected copy on a separate device or secure storage. The portable `.sqlite3` backup captures the tracker records and owner sign-in from PostgreSQL at one point in time.

To inspect a backup, restore it to a new SQLite file and launch the tracker on a separate web port. Substitute your own paths.

```powershell
python -m estate_tracker --restore "C:\path\to\backup.sqlite3" "C:\path\to\restored.sqlite3"
python -m estate_tracker --db "C:\path\to\restored.sqlite3" --port 8766
```

To recover into PostgreSQL, choose a new instance directory and an unused database port. The following commands import the backup and open the recovered copy separately on web port 8766. Close any tracker already using that web port before launching.

```powershell
$trackerRecovery = "$env:LOCALAPPDATA\BusinessExpenseTracker\recovery"
python -m estate_tracker --postgres-dir $trackerRecovery --postgres-port 5434 --import-sqlite "C:\path\to\backup.sqlite3"
python -m estate_tracker --postgres-dir $trackerRecovery --postgres-port 5434 --port 8766
```

Sign in with the password from the backup and compare balances, open items, and transaction history against the expected cutoff. PostgreSQL imports require an empty tracker database. To stop the recovery database, run `python -m estate_tracker --postgres-dir $trackerRecovery --stop-postgres`.

## Privacy and limitations

PostgreSQL and the web app listen on this computer's loopback interface. The PostgreSQL files and generated credentials are protected by Windows permissions. The database, downloaded backups, and Excel files are unencrypted at rest unless you protect them with device or storage encryption.

## Tests

Run `python -m unittest discover -s tests -v` from the project folder. On Windows with PostgreSQL 18 installed, set `$env:TRACKER_TEST_POSTGRES = '1'` before running the command to exercise migration, concurrent settlement, and backup recovery in isolated databases. Tests use fictional records.

The optional browser test uses installed Chrome, Node.js and Playwright Core. It launches an isolated SQLite tracker on a temporary loopback port. With `playwright-core` available to Node, run `node tests/browser.cjs`. Neither Node nor Playwright is needed to use the tracker.
