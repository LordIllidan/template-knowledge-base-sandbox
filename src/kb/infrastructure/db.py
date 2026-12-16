"""PostgreSQL connection pool. Every connection sees Apache AGE (`ag_catalog`) after `public`."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from psycopg import Connection, sql
from psycopg.rows import TupleRow
from psycopg_pool import ConnectionPool, PoolTimeout

from kb.application.tenancy import current_tenant

GRAPH = "knowledge"


def _configure(connection: Connection[TupleRow]) -> None:
    # AGE must be in shared_preload_libraries (docker/postgres, managed services); LOAD would need superuser.
    connection.execute("SET search_path = public, ag_catalog")
    connection.commit()


class Database:
    """`role`: the role every application transaction runs as (DATABASE_ROLE, e.g. kb_app); empty = the
    connecting user. Owner transactions (migrations, index DDL) keep the connecting user."""

    def __init__(self, url: str, min_size: int = 1, max_size: int = 10, role: str = "") -> None:
        self._pool = ConnectionPool(
            url, min_size=min_size, max_size=max_size, configure=_configure, open=False, kwargs={"autocommit": False}
        )
        self.role = role

    def open(self, *, wait: bool = True) -> None:
        """Open the pool. Long-running processes pass wait=False: they start without the database (liveness
        stays green, readiness reports it) and connect as soon as it is reachable."""
        self._pool.open(wait=wait, timeout=30)

    def close(self) -> None:
        self._pool.close()

    @contextmanager
    def transaction(self, *, owner: bool = False) -> Iterator[Connection[TupleRow]]:
        """A connection inside one transaction: committed on success, rolled back on error. It runs as `role`
        (unless `owner`) and for the current tenant: row level security (migration 0009) limits every table
        to that tenant."""
        with self._pool.connection() as connection, connection.transaction():
            if self.role and not owner:
                connection.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(self.role)))
            connection.execute("SELECT set_config('app.tenant', %s, true)", (current_tenant(),))
            yield connection

    @contextmanager
    def as_owner(self, connection: Connection[TupleRow]) -> Iterator[None]:
        """Inside a transaction: DDL (e.g. a new vector index) as the connecting user, then back to `role`."""
        if not self.role:
            yield
            return
        connection.execute("SET LOCAL ROLE NONE")
        try:
            yield
        finally:
            connection.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(self.role)))

    def isolates_tenants(self) -> bool:
        """False when the effective role bypasses row level security (superuser or BYPASSRLS)."""
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT NOT (rolsuper OR rolbypassrls) FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
        return bool(row and row[0])

    def ping(self, timeout: float = 2.0) -> bool:
        """Readiness: True when a connection answers within `timeout` seconds."""
        try:
            with self._pool.connection(timeout=timeout) as connection:
                return connection.execute("SELECT 1").fetchone() == (1,)
        except PoolTimeout:
            return False


def vector_literal(vector: Sequence[float]) -> str:
    """pgvector text form ('[0.1,0.2]'); cast to halfvec(n) in SQL."""
    return "[" + ",".join(f"{value:.6g}" for value in vector) + "]"
