"""Start and provision the tracker's private PostgreSQL cluster on Windows."""

from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import secrets
import subprocess
from tempfile import TemporaryDirectory
import time

from .postgres import PostgresDatabase, PostgresError


_HOST = "127.0.0.1"
_PORT = 5433
_DATABASE = "business_expense_tracker"
_APP_ROLE = "tracker_app"
_ADMIN_ROLE = "tracker_admin"
_DATA_DIR = "data"


def postgres_bin() -> Path:
    if os.name != "nt":
        raise PostgresError("Automatic local PostgreSQL setup requires Windows.")

    import winreg

    base = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "PostgreSQL" / "18"
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\PostgreSQL\Installations\postgresql-x64-18",
            access=winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as key:
            base = Path(winreg.QueryValueEx(key, "Base Directory")[0])
    except FileNotFoundError:
        pass

    binaries = base / "bin"
    if not all((binaries / name).is_file() for name in ("initdb.exe", "pg_ctl.exe")):
        raise PostgresError("Install PostgreSQL 18 for Windows to start the local tracker database.")
    return binaries


def _run(command: list[str], *, env: dict[str, str] | None = None, capture: bool = True) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=75,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        raise PostgresError(f"{Path(command[0]).name} timed out during local PostgreSQL setup.") from None


def _check(result: subprocess.CompletedProcess, action: str) -> None:
    if result.returncode:
        detail = (result.stdout or "").strip()
        raise PostgresError(f"{action} failed. {detail}".rstrip())


def _protect_directory(root: Path) -> None:
    """Replace inherited access before writing credentials or initializing the database."""
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = r"""
$ErrorActionPreference = 'Stop'
$directory = $env:ESTATE_TRACKER_PRIVATE_DIRECTORY
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$acl = [System.Security.AccessControl.DirectorySecurity]::new()
$acl.SetSecurityDescriptorSddlForm("D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;$sid)", 'Access')
[System.IO.Directory]::SetAccessControl($directory, $acl)
"""
    environment = os.environ | {"ESTATE_TRACKER_PRIVATE_DIRECTORY": str(root)}
    result = _run(
        [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        env=environment,
    )
    _check(result, "Securing the tracker database directory")


@contextmanager
def _cluster_lock(root: Path):
    """Serialize startup and shutdown across tracker processes."""
    import msvcrt

    deadline = time.monotonic() + 75
    with (root / "cluster.lock").open("a+b") as lock:
        lock.seek(0)
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as error:
                if error.errno != errno.EACCES:
                    raise
                if time.monotonic() >= deadline:
                    raise PostgresError("Another tracker process is still setting up PostgreSQL.") from None
                time.sleep(0.1)
        try:
            yield
        finally:
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def _credentials(root: Path) -> dict[str, str]:
    path = root / "credentials.json"
    if path.exists():
        try:
            credentials = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeError, ValueError):
            raise PostgresError("The tracker PostgreSQL credentials file is invalid.") from None
        if not isinstance(credentials, dict) or not all(
            isinstance(credentials.get(role), str) and credentials[role]
            for role in ("admin", "app")
        ):
            raise PostgresError("The tracker PostgreSQL credentials file is invalid.")
        return credentials

    if (root / _DATA_DIR).exists():
        raise PostgresError("The tracker PostgreSQL credentials file is missing for an existing database.")

    credentials = {role: secrets.token_urlsafe(32) for role in ("admin", "app")}
    staged = path.with_suffix(".new")
    staged.write_text(json.dumps(credentials), encoding="utf-8")
    staged.replace(path)
    return credentials


def _initialize_cluster(binaries: Path, root: Path, password: str, port: int) -> None:
    # Initialize in a staging directory so an interrupted initdb cannot leave a partial live cluster.
    with TemporaryDirectory(prefix="initialize-", dir=root) as stage:
        stage = Path(stage)
        password_file = stage / "password"
        password_file.write_text(password + "\n", encoding="ascii")
        data = stage / _DATA_DIR
        result = _run([
            str(binaries / "initdb.exe"), "-D", str(data), "-U", _ADMIN_ROLE,
            "--auth=scram-sha-256", f"--pwfile={password_file}", "--encoding=UTF8",
            "--no-locale", "--no-instructions", "-c", f"listen_addresses={_HOST}",
            "-c", f"port={port}",
        ])
        _check(result, "Initializing the tracker PostgreSQL cluster")
        data.rename(root / _DATA_DIR)


def _cluster_running(binaries: Path, data: Path) -> bool:
    result = _run([str(binaries / "pg_ctl.exe"), "status", "-D", str(data)])
    if result.returncode == 3:
        return False
    _check(result, "Checking the tracker PostgreSQL cluster")
    return True


def _provision_database(data: Path, credentials: dict[str, str], port: int) -> None:
    try:
        import psycopg
    except ImportError:
        raise PostgresError("Install the database driver with: python -m pip install -r requirements.txt") from None
    from psycopg import sql

    try:
        with psycopg.connect(
            host=_HOST, hostaddr=_HOST, port=port, dbname="postgres", user=_ADMIN_ROLE,
            password=credentials["admin"], connect_timeout=5, autocommit=True,
            sslmode="disable", gssencmode="disable",
        ) as admin:
            running_data = admin.execute("SHOW data_directory").fetchone()[0]
            if Path(running_data).resolve() != data:
                raise PostgresError("The selected port is in use by a different PostgreSQL cluster.")

            admin.execute("SET log_statement = 'none'")
            admin.execute("SET log_min_error_statement = 'panic'")
            role = admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (_APP_ROLE,)).fetchone()
            if role is None:
                # Send a SCRAM verifier to CREATE ROLE, never the plaintext app password.
                verifier = admin.pgconn.encrypt_password(
                    credentials["app"].encode("ascii"), _APP_ROLE.encode("ascii"), b"scram-sha-256",
                ).decode("ascii")
                admin.execute(sql.SQL(
                    "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}"
                ).format(sql.Identifier(_APP_ROLE), sql.Literal(verifier)))

            owner = admin.execute(
                "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = %s", (_DATABASE,),
            ).fetchone()
            if owner is None:
                admin.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(_DATABASE), sql.Identifier(_APP_ROLE),
                ))
            elif owner[0] != _APP_ROLE:
                raise PostgresError("The tracker PostgreSQL database is owned by a different role.")

            admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE postgres, template0, template1, {} FROM PUBLIC").format(
                sql.Identifier(_DATABASE),
            ))
    except psycopg.Error:
        raise PostgresError(f"Could not configure the tracker PostgreSQL database on port {port}.") from None


def ensure_local_postgres(root: Path, *, port: int = _PORT) -> PostgresDatabase:
    if not 1 <= port <= 65535:
        raise ValueError("Choose a PostgreSQL port from 1 to 65535.")
    binaries = postgres_bin()
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    if not (root / "credentials.json").is_file() and any(
        item.name not in {"cluster.lock", "credentials.new"} for item in root.iterdir()
    ):
        raise PostgresError("Choose a new, empty directory for the tracker PostgreSQL instance.")
    _protect_directory(root)
    with _cluster_lock(root):
        credentials = _credentials(root)
        data = root / _DATA_DIR
        if not data.exists():
            _initialize_cluster(binaries, root, credentials["admin"], port)

        if not _cluster_running(binaries, data):
            log = root / "postgresql.log"
            result = _run([
                str(binaries / "pg_ctl.exe"), "start", "-D", str(data), "-l", str(log), "-w", "-t", "60",
            ], capture=False)
            _check(result, f"Starting the tracker PostgreSQL cluster. Check {log}")

        _provision_database(data, credentials, port)
    return PostgresDatabase(name=_DATABASE, user=_APP_ROLE, password=credentials["app"], port=port)


def stop_local_postgres(root: Path) -> None:
    root = root.resolve()
    data = root / _DATA_DIR
    if not root.exists():
        return

    with _cluster_lock(root):
        if not data.exists():
            return
        binaries = postgres_bin()
        if _cluster_running(binaries, data):
            result = _run([
                str(binaries / "pg_ctl.exe"), "stop", "-D", str(data), "-m", "fast", "-w", "-t", "60",
            ])
            _check(result, "Stopping the tracker PostgreSQL cluster")
