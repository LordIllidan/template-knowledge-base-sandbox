"""Forward-only SQL migrations (migrations/NNNN_name.sql), applied in order, each in its own transaction,
under an advisory lock so parallel deployments cannot apply one twice."""

import logging
from pathlib import Path

from kb.infrastructure.db import Database

log = logging.getLogger(__name__)
_LOCK = 7_461_002


def migrate(database: Database, directory: Path) -> list[str]:
    applied: list[str] = []
    files = sorted(directory.glob("[0-9][0-9][0-9][0-9]_*.sql"))
    with database.transaction(owner=True) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))
        connection.execute(
            "CREATE TABLE IF NOT EXISTS schema_migration "
            "(version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {row[0] for row in connection.execute("SELECT version FROM schema_migration")}
        for file in files:
            if file.stem in done:
                continue
            log.info("applying migration %s", file.name)
            with connection.transaction():
                connection.execute(file.read_bytes())  # whole file: several statements, no parameters
                connection.execute("INSERT INTO schema_migration (version) VALUES (%s)", (file.stem,))
            applied.append(file.stem)
    return applied
