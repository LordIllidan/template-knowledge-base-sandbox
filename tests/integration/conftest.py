"""Integration tests run the real adapters against PostgreSQL 18 + pgvector + Apache AGE (docker/postgres,
started with Testcontainers). The sample corpus (eval/corpus) is ingested once per session; tests that
change data use their own sources and unique words."""

from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from testcontainers.community.postgres import PostgresContainer
from testcontainers.core.image import DockerImage

from kb.application.ports import AnswerDraft
from kb.bootstrap import Container, build
from kb.domain.model import ExtractedEntity, ExtractedRelation, Extraction, SearchHit
from kb.domain.ontology import Ontology
from kb.infrastructure.db import Database
from kb.infrastructure.migrations import migrate
from kb.infrastructure.ontology_rdf import load_ontology
from kb.infrastructure.settings import Settings

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.integration


class ScriptedModel:
    """Stands in for the external language model: facts per phrase found in the chunk."""

    FACTS: Sequence[tuple[str, Sequence[tuple[str, str]], Sequence[tuple[str, str, str]]]] = (
        (
            "ma siedzibę w Gdańsku",
            [("Nordwind Sp. z o.o.", "Organization"), ("Gdańsk", "Location")],
            [("Nordwind Sp. z o.o.", "headquarteredIn", "Gdańsk")],
        ),
        (
            "Nordwind produkuje dwie pompy",
            [("Nordwind", "Organization"), ("Aura 12", "Product"), ("Aura 20", "Product")],
            [("Nordwind", "manufactures", "Aura 12"), ("Nordwind", "manufactures", "Aura 20")],
        ),
        (
            "jest zgodny z RODO",
            [("Aura 12", "Product"), ("RODO", "Regulation")],
            [("Aura 12", "compliesWith", "RODO")],
        ),
        (
            "Anna Kowalska pracuje dla",
            [("Anna Kowalska", "Person"), ("Nordwind Sp. z o.o.", "Organization")],
            [("Anna Kowalska", "worksFor", "Nordwind Sp. z o.o.")],
        ),
        (
            "Zenon Zebrowski pracuje dla",
            [("Zenon Zebrowski", "Person"), ("Nordwind Sp. z o.o.", "Organization")],
            [("Zenon Zebrowski", "worksFor", "Nordwind Sp. z o.o.")],
        ),
        (
            "planuje wprowadzenie pompy Aura 30",
            [("Nordwind", "Organization"), ("Aura 30", "Product")],
            [("Nordwind", "manufactures", "Aura 30")],
        ),
    )

    def __init__(self, namespace: str) -> None:
        self._ns = namespace

    def extract(self, text: str, ontology: Ontology) -> Extraction:
        entities: list[ExtractedEntity] = []
        relations: list[ExtractedRelation] = []
        for phrase, found, facts in self.FACTS:
            if phrase in text:
                entities += [ExtractedEntity(name, f"{self._ns}{cls}") for name, cls in found]
                relations += [ExtractedRelation(s, f"{self._ns}{rel}", o) for s, rel, o in facts]
        return Extraction(tuple(entities), tuple(relations))

    def answer(self, question: str, contexts: Sequence[SearchHit]) -> AnswerDraft:
        return AnswerDraft(contexts[0].content, (contexts[0].chunk_id,))


@pytest.fixture(scope="session")
def postgres() -> Iterator[PostgresContainer]:
    """The database container itself (user and database `kb`), for tests that run its tools (pg_dump)."""
    image = DockerImage(path=str(ROOT / "docker" / "postgres"), tag="kb-postgres:test")
    with image, PostgresContainer(str(image), username="kb", password="kb", dbname="kb", driver=None) as container:
        yield container


@pytest.fixture(scope="session")
def database_url(postgres: PostgresContainer) -> str:
    url = postgres.get_connection_url()
    database = Database(url, max_size=1)
    database.open()
    migrate(database, ROOT / "migrations")
    database.close()
    return url


def settings_for(database_url: str, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": database_url,
        "sources_file": ROOT / "sources.yaml",
        "ontology_dir": ROOT / "ontology",
        "migrations_dir": ROOT / "migrations",
        "llm_provider": "recorded",
        "llm_recordings_dir": ROOT / "eval" / "recordings",
        "auth_dev_subject": "dev",
        "database_role": "kb_app",
    }
    values.update(overrides)
    return Settings.model_validate(values)


@pytest.fixture(scope="session")
def kb(database_url: str) -> Iterator[Container]:
    """The sample corpus ingested and extracted (scripted model), shared by read-only tests."""
    settings = settings_for(database_url)
    namespace = load_ontology(settings.ontology_dir).namespace
    container = build(settings, (ScriptedModel(namespace), "scripted"))
    for source in container.sources.sources:
        container.ingestion.sync_source(source)
    while container.worker.run_once():
        pass
    yield container
    container.close()
