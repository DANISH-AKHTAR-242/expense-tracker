"""Loopback PostgreSQL connections for the tracker ledger and application."""

from dataclasses import dataclass, field

try:
    import psycopg
    from psycopg.pq import TransactionStatus
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None


class PostgresError(RuntimeError):
    """Database error safe to log without connection details or financial values."""


@dataclass(frozen=True)
class PostgresDatabase:
    name: str
    user: str
    password: str = field(repr=False)
    port: int = 5433

    def connect(self):
        if psycopg is None:
            raise PostgresError("Install the database driver with: python -m pip install -r requirements.txt")
        try:
            connection = psycopg.connect(
                host="127.0.0.1", hostaddr="127.0.0.1", port=self.port,
                dbname=self.name, user=self.user, password=self.password,
                connect_timeout=5, sslmode="disable", gssencmode="disable",
                options="-c search_path=public -c lock_timeout=8000",
                autocommit=True, row_factory=dict_row, application_name="Business Expense Tracker",
            )
        except psycopg.Error:
            raise PostgresError(f"Could not connect to the tracker database on 127.0.0.1:{self.port}.") from None
        return PostgresConnection(connection)


class PostgresConnection:
    def __init__(self, connection):
        self._connection = connection

    @property
    def in_transaction(self):
        return self._connection.info.transaction_status in (TransactionStatus.INTRANS, TransactionStatus.INERROR)

    def begin_write(self):
        self.execute("BEGIN ISOLATION LEVEL READ COMMITTED")
        # Keep validation and posting serialized, including across tracker processes.
        self.execute("SELECT pg_advisory_xact_lock(1113084977)")

    def begin_snapshot(self):
        self.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")

    def execute(self, statement, parameters=None):
        try:
            if parameters is not None:
                # Shared ledger queries use positional placeholders outside SQL literals.
                statement = statement.replace("%", "%%").replace("?", "%s")
            return self._connection.execute(statement, parameters)
        except psycopg.Error:
            raise PostgresError("PostgreSQL could not complete a tracker statement.") from None

    def executemany(self, statement, parameters):
        statement = statement.replace("%", "%%").replace("?", "%s")
        try:
            with self._connection.cursor() as cursor:
                cursor.executemany(statement, parameters)
        except psycopg.Error:
            raise PostgresError("PostgreSQL could not save the tracker records.") from None

    def close(self):
        self._connection.close()
