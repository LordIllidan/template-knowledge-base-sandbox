"""The tenant a unit of work runs for. Every database transaction sets it (`app.tenant`), and PostgreSQL row
level security limits every table to that tenant (migration 0009), so a query cannot see or write another
tenant's data even if it forgets to filter. Single-tenant deployments run everything as DEFAULT_TENANT.
ALL_TENANTS is for maintenance that spans tenants (graph rebuild, ontology migration, audit retention): it may
read and change rows of every tenant but cannot create rows without a tenant."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

DEFAULT_TENANT = "default"
ALL_TENANTS = "*"

_current: ContextVar[str] = ContextVar("tenant", default=DEFAULT_TENANT)


def current_tenant() -> str:
    return _current.get()


def set_tenant(tenant: str) -> None:
    """For a request scope whose context ends with the request (API dependency)."""
    _current.set(tenant)


@contextmanager
def tenant_scope(tenant: str) -> Iterator[None]:
    token = _current.set(tenant)
    try:
        yield
    finally:
        _current.reset(token)
