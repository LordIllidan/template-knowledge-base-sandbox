"""Job queue in PostgreSQL (`FOR UPDATE SKIP LOCKED`): no extra infrastructure, transactional with the data.
Failed jobs are retried with exponential backoff and parked as `dead` after MAX_ATTEMPTS."""

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kb.application.ports import Job
from kb.application.tenancy import ALL_TENANTS, tenant_scope
from kb.infrastructure.db import Database

MAX_ATTEMPTS = 5
STALE_LOCK = "15 minutes"


class PostgresJobQueue:
    def __init__(self, database: Database) -> None:
        self._db = database

    def enqueue(self, kind: str, payload: Mapping[str, Any], dedupe_key: str | None = None) -> None:
        with self._db.transaction() as connection:
            connection.execute(
                "INSERT INTO job (kind, payload, dedupe_key) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                (kind, json.dumps(dict(payload)), dedupe_key),
            )

    def claim(self) -> Job | None:
        """The next due job of any tenant; the worker runs it in that job's tenant."""
        with tenant_scope(ALL_TENANTS), self._db.transaction() as connection:
            # A worker that died leaves its job running; take it back after STALE_LOCK.
            connection.execute(
                "UPDATE job SET status = 'queued', locked_at = NULL "
                "WHERE status = 'running' AND locked_at < now() - %s::interval",
                (STALE_LOCK,),
            )
            row = connection.execute(
                "UPDATE job SET status = 'running', locked_at = now(), attempts = attempts + 1, updated_at = now() "
                "WHERE id = (SELECT id FROM job WHERE status = 'queued' AND run_after <= now() "
                "ORDER BY run_after, id FOR UPDATE SKIP LOCKED LIMIT 1) "
                "RETURNING id, kind, payload, attempts, tenant_id"
            ).fetchone()
        if row is None:
            return None
        return Job(int(row[0]), str(row[1]), dict(row[2]), int(row[3]), str(row[4]))

    def complete(self, job_id: int) -> None:
        with self._db.transaction() as connection:
            connection.execute(
                "UPDATE job SET status = 'done', locked_at = NULL, updated_at = now() WHERE id = %s", (job_id,)
            )

    def fail(self, job_id: int, error: str) -> None:
        with self._db.transaction() as connection:
            connection.execute(
                "UPDATE job SET status = CASE WHEN attempts >= %(max)s THEN 'dead' ELSE 'queued' END, "
                "locked_at = NULL, last_error = %(error)s, updated_at = now(), "
                "run_after = now() + make_interval(secs => power(2, attempts) * 10) WHERE id = %(id)s",
                {"max": MAX_ATTEMPTS, "error": error[:2000], "id": job_id},
            )

    def last_enqueued(self, kind: str, dedupe_key: str) -> datetime | None:
        with self._db.transaction() as connection:
            row = connection.execute(
                "SELECT max(created_at) FROM job WHERE kind = %s AND dedupe_key = %s", (kind, dedupe_key)
            ).fetchone()
        return row[0] if row and row[0] else None

    def stats(self) -> tuple[int, float]:
        with tenant_scope(ALL_TENANTS), self._db.transaction() as connection:
            row = connection.execute(
                "SELECT count(*), coalesce(extract(epoch FROM now() - min(run_after)), 0) FROM job "
                "WHERE status = 'queued' AND run_after <= now()"
            ).fetchone()
        return (int(row[0]), float(row[1])) if row else (0, 0.0)

    def counts(self) -> dict[str, int]:
        with self._db.transaction() as connection:
            rows = connection.execute("SELECT status, count(*) FROM job GROUP BY status").fetchall()
        return {str(r[0]): int(r[1]) for r in rows}
