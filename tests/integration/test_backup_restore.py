"""Backup and restore as in docs/references/operations.md: `pg_dump -Fc` of the whole database, `pg_restore`
into a new database, then `kb migrate`, `kb graph-rebuild` and `kb eval` against the restored copy."""

import pytest
from testcontainers.community.postgres import PostgresContainer

from kb.bootstrap import Container, build
from kb.cli import main
from kb.domain.model import Principal
from tests.integration.conftest import ROOT, settings_for

pytestmark = pytest.mark.integration

DUMP = "/tmp/kb.dump"  # noqa: S108 -- a path inside the database container, not on the host
RESTORED = "kb_restored"


def run(postgres: PostgresContainer, *command: str) -> None:
    exit_code, output = postgres.exec(list(command))
    assert exit_code == 0, f"{' '.join(command)}: {output.decode('utf-8', errors='replace')}"


def test_dump_restored_into_a_new_database_answers_after_graph_rebuild(
    kb: Container, postgres: PostgresContainer, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    anna = kb.store.entities_by_label("Anna Kowalska", 1)[0].id
    neighbours = sorted(kb.graph.neighbourhood([anna], 2, []))
    run(postgres, "pg_dump", "-U", "kb", "-d", "kb", "-Fc", "-f", DUMP)
    run(postgres, "dropdb", "-U", "kb", "--if-exists", RESTORED)
    run(postgres, "createdb", "-U", "kb", RESTORED)
    run(postgres, "pg_restore", "-U", "kb", "-d", RESTORED, "--no-owner", "--exit-on-error", DUMP)
    restored_url = database_url.rsplit("/", 1)[0] + f"/{RESTORED}"

    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("DATABASE_URL", restored_url)
    monkeypatch.setenv("LLM_PROVIDER", "recorded")
    assert main(["migrate"]) == 0
    assert main(["graph-rebuild"]) == 0
    assert main(["eval"]) == 0

    restored = build(settings_for(restored_url))
    try:
        hits = restored.search.hybrid("Jak długa jest gwarancja na pompę ciepła?", Principal("tester"), 5)
        assert hits[0].document_uri == "gwarancja.md"
        assert sorted(restored.graph.neighbourhood([anna], 2, [])) == neighbours
    finally:
        restored.close()
