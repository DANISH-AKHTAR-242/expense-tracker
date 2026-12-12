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
3. Select the right workspace and project before using **Record activity**. Choose the relevant transaction type, enter the amount and date, and connect a bill, advance or project agreement where appropriate. For a partner-paid expense, select its project and record the partner; reimbursements link to that expense.
4. Use **Activity** and **Overview** to review cash movement and open items. Filter by date and project. Cash movement is not profit; an uncollected contract amount is not necessarily due today. Agreement collection figures may be unavailable when receipts cannot be attributed safely.
5. In **Reports & backup**, choose the desired scope and dates, review the selection, and download a workbook. Project workbooks are designed to use anonymous party labels and omit account information and private notes. Review the downloaded file before sharing it; a shared file can be copied or forwarded.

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
