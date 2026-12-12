"""Move financial records between PostgreSQL and the portable SQLite format."""

import os
from contextlib import closing
from itertools import islice, zip_longest
from pathlib import Path


# Keep this projection explicit so a schema mismatch cannot silently omit a field.
TABLE_COLUMNS = {
    "local_owner": ("id", "salt", "digest"),
    "workspaces": ("id", "name", "kind", "start_date"),
    "projects": ("id", "workspace_id", "name", "property"),
    "accounts": ("id", "workspace_id", "name", "kind", "opening_paise", "verified"),
    "events": (
        "id", "workspace_id", "project_id", "kind", "date", "amount_paise", "account_id",
        "target_account_id", "related_id", "advance_id", "agreement_id", "party",
        "reference", "note", "due_date", "cash_in_paise", "cash_out_paise", "event_key",
        "payload", "interest_paise",
    ),
    "postings": ("id", "event_id", "ledger_account", "signed_paise"),
    "allocations": ("id", "event_id", "item_id", "amount_paise"),
}


def _check_sqlite(db, database_id, *, require_owner=False):
    if db.execute("PRAGMA application_id").fetchone()[0] != database_id:
        raise ValueError("Choose a Business Expense Tracker database or backup.")
    tables = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'"
    )}
    if tables != TABLE_COLUMNS.keys():
        raise ValueError("The SQLite file uses a different tracker schema.")
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError("The SQLite records did not pass their integrity check.")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("The SQLite records did not pass their relationship check.")
    if require_owner and db.execute("SELECT 1 FROM local_owner WHERE id=1").fetchone() is None:
        raise ValueError("This backup does not contain an owner account.")


def _column_names(db, table):
    with closing(db.execute(f"SELECT * FROM {table} WHERE 1=0")) as cursor:
        return {column[0] for column in cursor.description}


def _rows(db, statement, columns):
    with closing(db.execute(statement)) as cursor:
        for row in cursor:
            yield tuple(row[column] for column in columns)


def _copy_records(source, target, *, to_postgres):
    next_ids = {}
    for table, columns in TABLE_COLUMNS.items():
        source_columns = _column_names(source, table)
        projection = ", ".join(columns)
        source_projection = projection
        if to_postgres and table == "events" and source_columns == set(columns) - {"agreement_id"}:
            source_projection = projection.replace("agreement_id", "NULL AS agreement_id")
        elif source_columns != set(columns):
            raise ValueError(f"The source uses a different tracker schema for {table}.")
        if _column_names(target, table) != set(columns):
            raise ValueError(f"The destination uses a different tracker schema for {table}.")

        source_query = f"SELECT {source_projection} FROM {table} ORDER BY id"
        target_query = f"SELECT {projection} FROM {table} ORDER BY id"
        placeholders = ", ".join("?" for _ in columns)
        identity = " OVERRIDING SYSTEM VALUE" if to_postgres and table != "local_owner" else ""
        statement = f"INSERT INTO {table} ({projection}){identity} VALUES ({placeholders})"
        records = _rows(source, source_query, columns)
        last_id = 0
        with closing(records):
            while batch := list(islice(records, 500)):
                target.executemany(statement, batch)
                last_id = batch[-1][0]

        with (
            closing(_rows(source, source_query, columns)) as originals,
            closing(_rows(target, target_query, columns)) as copies,
        ):
            if any(original != copy for original, copy in zip_longest(originals, copies)):
                raise ValueError(f"Copied rows did not match the source for {table}.")

        if to_postgres and table != "local_owner" and last_id > 0:
            next_ids[table] = last_id + 1
    return next_ids


def migrate_sqlite(database, source: Path, *, explicit=False):
    """Import the legacy file once into an empty PostgreSQL database."""
    from .server import DATABASE_ID, connect

    with closing(database.connect()) as target:
        target.begin_write()
        target.execute("CREATE TABLE IF NOT EXISTS tracker_migration ("
                       "id INTEGER PRIMARY KEY CHECK (id = 1))")
        completed = target.execute("SELECT id FROM tracker_migration WHERE id=1").fetchone()
        if completed is not None and not explicit:
            target.execute("COMMIT")
            return False

        imported = source.exists() or explicit
        if imported:
            if not source.is_file():
                raise ValueError("The SQLite tracker database or backup does not exist.")
            if any(target.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in TABLE_COLUMNS):
                raise ValueError("Import requires an empty PostgreSQL tracker database.")
            with closing(connect(source, readonly=True)) as original:
                original.execute("BEGIN")
                _check_sqlite(original, DATABASE_ID)
                target.execute("SET CONSTRAINTS ALL DEFERRED")
                next_ids = _copy_records(original, target, to_postgres=True)
                target.execute("SET CONSTRAINTS ALL IMMEDIATE")
                for table, next_id in next_ids.items():
                    # Unlike setval(), an identity restart is rolled back with the import.
                    target.execute(f"ALTER TABLE {table} ALTER COLUMN id RESTART WITH {next_id}")

        target.execute("INSERT INTO tracker_migration VALUES (1) ON CONFLICT DO NOTHING")
        target.execute("COMMIT")
        return imported


def export_backup(database, target: Path):
    """Write a verified, standalone SQLite backup of one PostgreSQL snapshot."""
    from .server import DATABASE_ID, connect, initialize

    try:
        descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise ValueError("The destination already exists. Choose a new file.") from exc
    os.close(descriptor)

    try:
        initialize(target)
        with closing(database.connect()) as original, closing(connect(target)) as copy:
            copy.execute("PRAGMA journal_mode = DELETE")
            original.begin_snapshot()
            copy.execute("BEGIN IMMEDIATE")
            copy.execute("PRAGMA defer_foreign_keys = ON")
            _copy_records(original, copy, to_postgres=False)
            _check_sqlite(copy, DATABASE_ID, require_owner=True)
            copy.execute("COMMIT")
            original.execute("COMMIT")
    except BaseException:
        target.unlink(missing_ok=True)
        raise
