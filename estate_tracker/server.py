"""Loopback-only owner application and HTTP interface."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
import webbrowser
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import ledger
from .postgres import PostgresDatabase, PostgresError
from .workbook import build_workbook


INDIA = timezone(timedelta(hours=5, minutes=30), "IST")
COOKIE_NAME = "business_tracker_session"
SESSION_SECONDS = 8 * 60 * 60
DATABASE_ID = 0x42585431
STATIC = Path(__file__).resolve().parent / "static"
MAX_REQUEST = 32 * 1024
EXCEL_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/styles.css": ("styles.css", "text/css; charset=utf-8"),
}


class RequestError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    target = f"{path.resolve().as_uri()}?mode=ro" if readonly else str(path)
    db = sqlite3.connect(target, uri=readonly, isolation_level=None, timeout=8)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA trusted_schema = OFF")
    return db


def initialize(path: Path) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(connect(path)) as db:
        identifier = db.execute("PRAGMA application_id").fetchone()[0]
        if identifier not in (0, DATABASE_ID):
            raise ValueError("This file is not a Business Expense Tracker database.")
        if identifier == 0 and db.execute(
            "SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1"
        ).fetchone():
            raise ValueError("Choose a new or existing Business Expense Tracker database.")
        db.execute(f"PRAGMA application_id = {DATABASE_ID}")
        db.execute("PRAGMA journal_mode = WAL")
        ledger.init(db)
        db.execute(
            "CREATE TABLE IF NOT EXISTS local_owner ("
            "id INTEGER PRIMARY KEY CHECK(id = 1), salt BLOB NOT NULL, digest BLOB NOT NULL)"
        )


def initialize_postgres(database: PostgresDatabase) -> None:
    with closing(database.connect()) as db:
        db.begin_write()
        ledger.init(db)
        db.execute(
            "CREATE TABLE IF NOT EXISTS local_owner ("
            "id INTEGER PRIMARY KEY CHECK(id = 1), salt BYTEA NOT NULL, digest BYTEA NOT NULL)"
        )
        db.execute("COMMIT")


def verified_backup(source: Path, target: Path) -> None:
    """Create a consistent, verified copy without replacing an existing target."""
    if not source.is_file():
        raise ValueError("The source database does not exist.")
    if not target.parent.is_dir():
        raise ValueError("Choose an existing folder for the restored database.")
    try:
        descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise ValueError("The destination already exists. Choose a new file.") from exc
    os.close(descriptor)
    try:
        with closing(connect(source, readonly=True)) as original, closing(connect(target)) as copy:
            if original.execute("PRAGMA application_id").fetchone()[0] != DATABASE_ID:
                raise ValueError("Choose a Business Expense Tracker database or backup.")
            original.backup(copy)
            if copy.execute("PRAGMA quick_check").fetchall()[0][0] != "ok":
                raise ValueError("The copied database did not pass its integrity check.")
            if copy.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("The copied records did not pass their relationship check.")
            if copy.execute("SELECT 1 FROM local_owner WHERE id=1").fetchone() is None:
                raise ValueError("This backup does not contain an owner account.")
    except (ValueError, sqlite3.Error, OSError):
        target.unlink(missing_ok=True)
        raise


def password_digest(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=1 << 15, r=8, p=1, maxmem=64 << 20
    )


class OwnerSessions:
    def __init__(self):
        self.lock = threading.Lock()
        self.tokens: dict[str, tuple[str, float]] = {}
        self.failures = 0
        self.blocked_until = 0.0

    def issue(self, old: str | None) -> tuple[str, str]:
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self.lock:
            now = time.monotonic()
            self.tokens = {key: value for key, value in self.tokens.items() if value[1] > now}
            if old:
                self.tokens.pop(old, None)
            if len(self.tokens) >= 16:
                self.tokens.pop(next(iter(self.tokens)))
            self.tokens[token] = (csrf, now + SESSION_SECONDS)
            self.failures = 0
            self.blocked_until = 0.0
        return token, csrf

    def lookup(self, token: str | None) -> str | None:
        with self.lock:
            if token and token in self.tokens:
                csrf, until = self.tokens[token]
                if until > time.monotonic():
                    return csrf
                self.tokens.pop(token, None)
        return None

    def revoke(self, token: str | None) -> None:
        with self.lock:
            if token:
                self.tokens.pop(token, None)

    def check_login(self) -> None:
        with self.lock:
            if self.blocked_until > time.monotonic():
                raise RequestError("Too many attempts. Wait 30 seconds and try again.", 429)

    def failed_login(self) -> None:
        with self.lock:
            self.failures += 1
            if self.failures >= 5:
                self.failures = 0
                self.blocked_until = time.monotonic() + 30


class TrackerServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, database: Path | PostgresDatabase, port: int, *, legacy_database: Path | None = None):
        self.database = database
        self.sessions = OwnerSessions()
        self.credentials_lock = threading.Lock()
        super().__init__(("127.0.0.1", port), TrackerHandler)
        try:
            if isinstance(database, PostgresDatabase):
                from .postgres_storage import migrate_sqlite

                initialize_postgres(database)
                if legacy_database is not None:
                    migrate_sqlite(database, legacy_database)
            else:
                initialize(database)
        except BaseException:
            self.server_close()
            raise
        self.authority = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.authority}"

    def connect(self):
        if isinstance(self.database, PostgresDatabase):
            return self.database.connect()
        return connect(self.database)

    def backup(self, target: Path):
        if isinstance(self.database, PostgresDatabase):
            from .postgres_storage import export_backup

            export_backup(self.database, target)
        else:
            verified_backup(self.database, target)


class TrackerHandler(BaseHTTPRequestHandler):
    server: TrackerServer

    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def log_message(self, *_args):
        # Paths may include selected report identifiers. Do not keep a request log.
        return

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def response(self, status, data: bytes, content_type: str, extra=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        )
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def json(self, payload, status=200, extra=()):
        self.response(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                      "application/json; charset=utf-8", extra)

    def token(self):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        return cookies[COOKIE_NAME].value if COOKIE_NAME in cookies else None

    def require_owner(self, *, write=False):
        csrf = self.server.sessions.lookup(self.token())
        if csrf is None:
            raise RequestError("Sign in to continue.", 401)
        supplied = self.headers.get("X-CSRF-Token", "")
        if write and not hmac.compare_digest(csrf.encode(), supplied.encode()):
            raise RequestError("Your session changed. Reload and try again.", 403)
        return csrf

    def body(self):
        if self.headers.get_content_type() != "application/json":
            raise RequestError("Send a JSON request.", 415)
        if self.headers.get("Transfer-Encoding"):
            raise RequestError("Unsupported request encoding.")
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise RequestError("Invalid request size.") from exc
        if not 0 < size <= MAX_REQUEST:
            raise RequestError("Request is empty or too large.", 413)
        try:
            value = json.loads(self.rfile.read(size).decode("utf-8"))
        except (UnicodeError, ValueError, RecursionError) as exc:
            raise RequestError("Invalid JSON request.") from exc
        if not isinstance(value, dict):
            raise RequestError("Send a JSON object.")
        return value

    def dispatch(self):
        try:
            origin = self.headers.get("Origin")
            if (self.headers.get_all("Host") != [self.server.authority]
                    or origin not in (None, self.server.origin)
                    or self.headers.get("Sec-Fetch-Site") == "cross-site"):
                raise RequestError("Open the tracker using its local address.", 403)
            parts = urlsplit(self.path)
            if parts.scheme or parts.netloc:
                raise RequestError("Invalid local request.")
            if self.command == "GET" and parts.path in ASSETS:
                filename, content_type = ASSETS[parts.path]
                self.response(200, (STATIC / filename).read_bytes(), content_type)
                return
            if not parts.path.startswith("/api/"):
                raise RequestError("Page not found.", 404)
            self.api(parts.path, parts.query)
        except RequestError as exc:
            self.json({"error": str(exc)}, exc.status)
        except ledger.LedgerError as exc:
            self.json({"error": str(exc)}, 400)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except (OSError, sqlite3.Error, PostgresError, ValueError, OverflowError) as exc:
            print(f"Tracker request failed: {type(exc).__name__}", file=sys.stderr)
            self.json({"error": "The tracker could not complete that request. Try again."}, 500)

    def parameters(self, query):
        values = parse_qs(query, keep_blank_values=True, max_num_fields=12)
        if any(len(items) != 1 for items in values.values()):
            raise RequestError("Choose one workspace, project, and date range.")
        params = {}
        for name in ("workspace_id", "project_id"):
            raw = values.get(name, [""])[0]
            if raw:
                if not raw.isascii() or not raw.isdecimal() or len(raw) > 15 or not int(raw):
                    raise RequestError(f"Invalid {name.removesuffix('_id')}.")
                params[name] = int(raw)
        for name in ("start", "end"):
            if values.get(name, [""])[0]:
                params[name] = values[name][0]
        return params

    def owner_login(self, setup: bool):
        password = self.body().get("password")
        if not isinstance(password, str) or not 1 <= len(password) <= 512:
            raise RequestError("Enter your password.")
        if setup and len(password) < 12:
            raise RequestError("Choose a password with at least 12 characters.")
        with self.server.credentials_lock, closing(self.server.connect()) as db:
            existing = db.execute("SELECT salt, digest FROM local_owner WHERE id=1").fetchone()
            if setup:
                if existing:
                    raise RequestError("The owner account already exists. Sign in instead.", 409)
                salt = secrets.token_bytes(16)
                digest = password_digest(password, salt)
                added = db.execute(
                    "INSERT INTO local_owner VALUES (1, ?, ?) ON CONFLICT (id) DO NOTHING", (salt, digest)
                )
                if not added.rowcount:
                    raise RequestError("The owner account already exists. Sign in instead.", 409)
            else:
                self.server.sessions.check_login()
                if not existing or not hmac.compare_digest(
                    existing["digest"], password_digest(password, existing["salt"])
                ):
                    self.server.sessions.failed_login()
                    raise RequestError("The password did not match.", 401)
            token, csrf = self.server.sessions.issue(self.token())
        cookie = f"{COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_SECONDS}"
        self.json({"configured": True, "authenticated": True, "csrf": csrf},
                  extra=(("Set-Cookie", cookie),))

    def api(self, path, query):
        if self.command == "POST" and path in ("/api/setup", "/api/login"):
            self.owner_login(path == "/api/setup")
            return
        if self.command == "GET" and path == "/api/session":
            with closing(self.server.connect()) as db:
                configured = db.execute("SELECT 1 FROM local_owner WHERE id=1").fetchone() is not None
            csrf = self.server.sessions.lookup(self.token())
            self.json({"configured": configured, "authenticated": bool(csrf), **({"csrf": csrf} if csrf else {})})
            return
        self.require_owner(write=self.command == "POST")
        if self.command == "POST" and path == "/api/logout":
            self.server.sessions.revoke(self.token())
            self.json({"configured": True, "authenticated": False}, extra=(
                ("Set-Cookie", f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"),
            ))
            return
        if self.command == "GET" and path == "/api/backup":
            with tempfile.TemporaryDirectory(prefix="tracker-backup-") as folder:
                target = Path(folder) / "tracker.sqlite3"
                self.server.backup(target)
                stamp = datetime.now(INDIA).strftime("%Y-%m-%d")
                self.response(200, target.read_bytes(), "application/octet-stream", extra=(
                    ("Content-Disposition", f'attachment; filename="tracker-backup-{stamp}.sqlite3"'),
                ))
            return
        with closing(self.server.connect()) as db:
            if self.command == "GET" and path in ("/api/state", "/api/export"):
                params = self.parameters(query)
                if path == "/api/export" and "workspace_id" not in params:
                    raise RequestError("Choose a business or project for this report.")
                result = ledger.state(db, **params)
                if path == "/api/state":
                    self.json(result)
                else:
                    if not result.get("workspace_id"):
                        raise RequestError("Choose a business or project for this report.")
                    if not any(item["id"] == params["workspace_id"] and item["kind"] == "business"
                               for item in result["workspaces"]):
                        raise RequestError("Choose a business or project for this report.")
                    project = params.get("project_id")
                    if result["workspace_id"] != params["workspace_id"] or result.get("project_id") != project:
                        raise RequestError("The requested report scope was not found.", 404)
                    generated = datetime.now(INDIA).isoformat(timespec="seconds")
                    content = build_workbook(result, generated)
                    stamp = datetime.now(INDIA).strftime("%Y-%m-%d")
                    label = "project" if project else "business"
                    self.response(200, content, EXCEL_MIME, extra=(
                        ("Content-Disposition", f'attachment; filename="{label}-report-{stamp}.xlsx"'),
                    ))
                return
            actions = {
                "/api/workspaces": ledger.create_workspace,
                "/api/projects": ledger.create_project,
                "/api/accounts": ledger.create_account,
                "/api/events": ledger.post_event,
            }
            if self.command == "POST" and path in actions:
                self.json(actions[path](db, self.body()), 201)
                return
        raise RequestError("This action is unavailable.", 404)


def default_database() -> Path:
    root = Path(os.environ["LOCALAPPDATA"]) if os.environ.get("LOCALAPPDATA") else Path.home() / ".local" / "share"
    return root / "BusinessExpenseTracker" / "tracker.sqlite3"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Start the private Business Expense Tracker.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--db", type=Path, help="open a SQLite database file for legacy access or recovery")
    mode.add_argument("--restore", nargs=2, metavar=("BACKUP", "NEW_DATABASE"), type=Path,
                      help="verify and restore a backup into a new SQLite file")
    mode.add_argument("--import-sqlite", metavar="BACKUP", type=Path,
                      help="import a tracker SQLite file into an empty PostgreSQL database")
    mode.add_argument("--stop-postgres", action="store_true", help="stop the tracker's PostgreSQL instance")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--postgres-dir", type=Path, help="use a separate local PostgreSQL instance directory")
    parser.add_argument("--postgres-port", type=int, default=5433, help="local PostgreSQL port (default 5433)")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.restore:
            verified_backup(*args.restore)
            print(f"Verified copy created at {args.restore[1].resolve()}")
            return
        legacy_database = None
        if args.db is not None:
            database = args.db.resolve()
        else:
            from .local_postgres import ensure_local_postgres, stop_local_postgres

            source = default_database()
            root = (args.postgres_dir or (source.parent / "postgresql")).resolve()
            if args.stop_postgres:
                stop_local_postgres(root)
                print("Tracker PostgreSQL is stopped.")
                return
            database = ensure_local_postgres(root, port=args.postgres_port)
            if args.import_sqlite is not None:
                from .postgres_storage import migrate_sqlite

                initialize_postgres(database)
                migrate_sqlite(database, args.import_sqlite.resolve(), explicit=True)
                print("Verified tracker records imported into PostgreSQL.")
                return
            if args.postgres_dir is None:
                legacy_database = source
        with TrackerServer(database, args.port, legacy_database=legacy_database) as server:
            print(f"Business Expense Tracker: {server.origin}", flush=True)
            print("Keep this window open while you work. Press Ctrl+C to close.", flush=True)
            if not args.no_browser:
                webbrowser.open(server.origin)
            server.serve_forever()
    except KeyboardInterrupt:
        return
    except (ValueError, OSError, sqlite3.Error, PostgresError) as exc:
        parser.exit(1, f"{exc}\n")
