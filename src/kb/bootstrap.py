"""Composition root: the only module that picks adapters for ports, based on Settings."""

from dataclasses import dataclass
from pathlib import Path

import yaml

from kb.application.answering import AnsweringService
from kb.application.communities import CommunityService
from kb.application.curation import CurationService
from kb.application.evaluation import EvaluationService
from kb.application.extraction import ExtractionService
from kb.application.guard import ApiGuard, Limits
from kb.application.ingestion import IngestionService
from kb.application.ontology_versions import OntologyVersionService
from kb.application.ports import (
    AnswerJudge,
    ChunkContextualizer,
    CommunitySummarizer,
    Embedder,
    EmbeddingSpace,
    LanguageModel,
    Reranker,
)
from kb.application.resolution import EntityResolutionService
from kb.application.search import SearchService
from kb.application.sources import SourcesConfig, parse_sources
from kb.application.usage import UsageMeter
from kb.application.worker import Worker
from kb.domain.ontology import Ontology
from kb.infrastructure.clock import SystemClock
from kb.infrastructure.cloud_connectors import ConfluenceConnector, S3Connector, SharePointConnector
from kb.infrastructure.communities import LouvainDetector
from kb.infrastructure.connectors import FilesystemConnector, GitConnector, HttpConnector
from kb.infrastructure.db import Database
from kb.infrastructure.embedders import HashEmbedder, OpenAICompatibleEmbedder
from kb.infrastructure.graph import AgeGraphIndex
from kb.infrastructure.llm import (
    ClaudeCommunitySummarizer,
    ClaudeContextualizer,
    ClaudeJudge,
    ClaudeLanguageModel,
    FactListSummarizer,
    NoLanguageModel,
    RecordedLanguageModel,
    TitleContextualizer,
)
from kb.infrastructure.ontology_rdf import load_ontology
from kb.infrastructure.parsers import DefaultParser, DoclingServeOcr
from kb.infrastructure.postgres import PostgresStore
from kb.infrastructure.queue import PostgresJobQueue
from kb.infrastructure.rerankers import ClaudeReranker, HttpReranker
from kb.infrastructure.settings import Settings


def load_sources(path: Path) -> SourcesConfig:
    return parse_sources(yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {})


def make_embedder(settings: Settings, usage: UsageMeter | None = None) -> Embedder:
    space = EmbeddingSpace(settings.embedding_space, settings.embedding_model, settings.embedding_dimensions)
    if settings.embedding_provider == "openai":
        return OpenAICompatibleEmbedder(
            space,
            settings.embedding_base_url,
            settings.embedding_api_key.get_secret_value(),
            batch_size=settings.embedding_batch_size,
            send_dimensions=settings.embedding_send_dimensions,
            usage=usage,
        )
    return HashEmbedder(space)


def make_language_model(settings: Settings, usage: UsageMeter | None = None) -> tuple[LanguageModel, str]:
    if settings.llm_provider == "claude":
        model = ClaudeLanguageModel(settings.llm_extraction_model, settings.llm_answer_model, usage=usage)
        return model, settings.llm_extraction_model
    if settings.llm_provider == "recorded":
        return RecordedLanguageModel(settings.llm_recordings_dir), "recorded"
    return NoLanguageModel(), "none"


def make_contextualizer(settings: Settings, usage: UsageMeter | None = None) -> ChunkContextualizer:
    if settings.llm_provider == "claude":
        return ClaudeContextualizer(settings.llm_context_model, usage=usage)
    return TitleContextualizer()


def make_summarizer(settings: Settings, usage: UsageMeter | None = None) -> CommunitySummarizer:
    if settings.llm_provider == "claude":
        return ClaudeCommunitySummarizer(settings.llm_context_model, usage=usage)
    return FactListSummarizer()


def make_reranker(settings: Settings, usage: UsageMeter | None = None) -> Reranker | None:
    if settings.rerank_provider == "claude":
        return ClaudeReranker(settings.rerank_model, usage=usage)
    if settings.rerank_provider == "http":
        return HttpReranker(
            settings.rerank_base_url,
            settings.rerank_api_key.get_secret_value(),
            settings.rerank_model,
            settings.rerank_style,
            usage=usage,
        )
    return None


def make_judge(settings: Settings, usage: UsageMeter | None = None) -> AnswerJudge | None:
    return ClaudeJudge(settings.llm_judge_model, usage=usage) if settings.llm_provider == "claude" else None


@dataclass(frozen=True)
class Container:
    settings: Settings
    database: Database
    store: PostgresStore
    graph: AgeGraphIndex
    queue: PostgresJobQueue
    ontology: Ontology
    sources: SourcesConfig
    ingestion: IngestionService
    extraction: ExtractionService
    search: SearchService
    answering: AnsweringService
    evaluation: EvaluationService
    worker: Worker
    usage: UsageMeter
    resolution: EntityResolutionService
    curation: CurationService
    ontology_versions: OntologyVersionService
    communities: CommunityService
    guard: ApiGuard

    def close(self) -> None:
        self.database.close()


def build(
    settings: Settings,
    language_model: tuple[LanguageModel, str] | None = None,
    judge: AnswerJudge | None = None,
) -> Container:
    """Wire everything from settings; `language_model` (model, name) and `judge` replace the configured ones
    (tests)."""
    usage = UsageMeter()
    database = Database(settings.database_url, role=settings.database_role)
    database.open(wait=False)
    store = PostgresStore(database)
    graph = AgeGraphIndex(database, store)
    queue = PostgresJobQueue(database)
    ontology = load_ontology(settings.ontology_dir)
    sources = load_sources(settings.sources_file)
    embedder = make_embedder(settings, usage)
    model, model_name = language_model or make_language_model(settings, usage)

    ingestion = IngestionService(
        store,
        store,
        graph,
        embedder,
        DefaultParser(DoclingServeOcr(settings.ocr_url, settings.ocr_convert_path) if settings.ocr_url else None),
        {
            "filesystem": FilesystemConnector(settings.ingest_root),
            "http": HttpConnector(),
            "git": GitConnector(settings.git_username, settings.git_token.get_secret_value()),
            "confluence": ConfluenceConnector(settings.confluence_user, settings.confluence_token.get_secret_value()),
            "s3": S3Connector(),
            "sharepoint": SharePointConnector(
                settings.sharepoint_tenant_id,
                settings.sharepoint_client_id,
                settings.sharepoint_client_secret.get_secret_value(),
            ),
        },
        queue,
        make_contextualizer(settings, usage),
    )
    extraction = ExtractionService(store, store, graph, model, embedder, ontology, sources, model_name)
    search = SearchService(
        store, store, graph, embedder, ontology, make_reranker(settings, usage), settings.rerank_candidates
    )
    communities = CommunityService(
        store,
        store,
        store,
        LouvainDetector(),
        make_summarizer(settings, usage),
        ontology,
        settings.community_min_size,
    )
    answering = AnsweringService(search, model, communities)
    evaluation = EvaluationService(search, model, ontology, answering, judge or make_judge(settings, usage), usage)
    resolution = EntityResolutionService(
        store,
        store,
        graph,
        embedder,
        name_similarity=settings.entity_name_similarity,
        vector_similarity=settings.entity_vector_similarity,
        auto_merge_above=settings.entity_auto_merge_above,
    )
    worker = Worker(
        queue,
        store,
        sources,
        ingestion,
        extraction,
        SystemClock(),
        resolution,
        settings.entity_resolution_minutes,
        communities,
        settings.community_minutes,
        lambda: store.prune(settings.audit_retention_days),
    )
    return Container(
        settings,
        database,
        store,
        graph,
        queue,
        ontology,
        sources,
        ingestion,
        extraction,
        search,
        answering,
        evaluation,
        worker,
        usage,
        resolution,
        CurationService(store, extraction, resolution, ontology),
        OntologyVersionService(store, store, graph, ontology),
        communities,
        ApiGuard(
            store,
            store,
            Limits(
                settings.rate_limit_read_per_minute,
                settings.rate_limit_answer_per_minute,
                settings.rate_limit_write_per_minute,
            ),
            store_queries=settings.audit_store_queries,
        ),
    )
