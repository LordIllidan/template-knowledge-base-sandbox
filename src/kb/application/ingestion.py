"""Ingestion: fetch -> parse -> hash -> chunk -> embed -> queue extraction. Incremental by design: an unchanged
document costs one hash comparison, a changed one re-embeds and re-extracts only its changed chunks, and a
removed one takes its facts with it (relations live only as long as a chunk proves them)."""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace

from kb.application.ports import (
    ChunkContextualizer,
    ChunkText,
    Connector,
    DocumentStore,
    Embedder,
    GraphIndex,
    JobQueue,
    KnowledgeStore,
    Parser,
    RawDocument,
    StoredChunk,
)
from kb.application.sources import Source
from kb.domain.text import TextChunk, chunk_markdown, content_hash, embedding_text

log = logging.getLogger(__name__)

EXTRACT_CHUNK = "extract_chunk"
EMBED_BATCH = 64


@dataclass(frozen=True, slots=True)
class ChunkPlan:
    keep: dict[int, int]
    insert: list[TextChunk]
    delete: list[int]


def plan_chunk_changes(existing: list[StoredChunk], new: list[TextChunk]) -> ChunkPlan:
    """Reuse stored chunks whose content hash is unchanged (keeping their embeddings and facts), insert
    the rest and delete stored chunks that no longer occur."""
    available: dict[str, list[StoredChunk]] = {}
    for stored in existing:
        available.setdefault(stored.content_hash, []).append(stored)
    keep: dict[int, int] = {}
    insert: list[TextChunk] = []
    for chunk in new:
        reusable = available.get(chunk.content_hash)
        if reusable:
            keep[reusable.pop(0).id] = chunk.ordinal
        else:
            insert.append(chunk)
    delete = [stored.id for stored in existing if stored.id not in keep]
    return ChunkPlan(keep, insert, delete)


@dataclass(slots=True)
class SyncReport:
    source_id: str
    seen: int = 0
    changed: int = 0
    unchanged: int = 0
    deleted: int = 0
    chunks_embedded: int = 0
    chunks_contextualized: int = 0
    extractions_queued: int = 0
    failed: int = 0
    pruned_relations: int = 0


class IngestionService:
    def __init__(
        self,
        documents: DocumentStore,
        knowledge: KnowledgeStore,
        graph: GraphIndex,
        embedder: Embedder,
        parser: Parser,
        connectors: Mapping[str, Connector],
        queue: JobQueue,
        contextualizer: ChunkContextualizer | None = None,
    ) -> None:
        self._documents = documents
        self._knowledge = knowledge
        self._graph = graph
        self._embedder = embedder
        self._parser = parser
        self._connectors = connectors
        self._queue = queue
        self._contextualizer = contextualizer

    def sync_source(self, source: Source) -> SyncReport:
        report = SyncReport(source.id)
        connector = self._connectors[source.connector]
        self._documents.ensure_source(source.id, source.connector)
        seen: set[str] = set()
        for raw in connector.fetch(source.options):
            seen.add(raw.uri)
            report.seen += 1
            try:
                self._sync_document(source, raw, report)
            except Exception:
                # One broken document must not stop the source; it is retried on the next sync.
                log.exception("ingestion failed for %s", raw.uri)
                report.failed += 1
        if seen:
            report.deleted = self._documents.delete_missing_documents(source.id, seen)
        else:
            # An empty listing is far more often an outage or a wrong path than a deleted source: keep the data.
            log.warning("source %s listed no documents: nothing deleted (remove documents explicitly)", source.id)
        relation_ids, entity_ids = self._knowledge.prune_orphans()
        self._graph.delete(relation_ids, entity_ids)
        report.pruned_relations = len(relation_ids)
        log.info("synced %s: %s", source.id, report)
        return report

    def _sync_document(self, source: Source, raw: RawDocument, report: SyncReport) -> None:
        parsed = self._parser.parse(raw)
        if source.acl and not parsed.acl:
            parsed = type(parsed)(parsed.uri, parsed.title, parsed.text, source.acl, parsed.metadata)
        contextualizer = self._contextualizer if source.contextualize else None
        # The contextualizer version is part of the digest: a new one reprocesses the document.
        version = contextualizer.version if contextualizer else ""
        digest = content_hash(f"{parsed.title}\n{parsed.text}\n{','.join(sorted(parsed.acl))}\n{version}")
        if self._documents.document_hash(source.id, parsed.uri) == digest:
            report.unchanged += 1
            return

        document_id = self._documents.save_document(source.id, parsed)
        chunks = chunk_markdown(parsed.text, source.chunking.max_chars, source.chunking.overlap_chars)
        stored = self._documents.chunks_of(document_id)
        plan = plan_chunk_changes(stored, chunks)
        new_ids = self._documents.apply_chunk_changes(document_id, plan.keep, plan.insert, plan.delete, digest)
        report.changed += 1
        # Kept chunks need new vectors only when their context is redone (new contextualizer version).
        stale = [s.id for s in stored if s.id in plan.keep and s.context_version != version] if version else []
        texts = self._documents.chunk_texts([*new_ids, *stale])
        if contextualizer is not None and texts:
            contexts = contextualizer.contexts(
                parsed.title, parsed.text, [embedding_text(t.heading, t.content) for t in texts]
            )
            by_id = {t.id: context for t, context in zip(texts, contexts, strict=True)}
            self._documents.set_chunk_contexts(by_id, version)
            texts = [replace(t, context=by_id[t.id]) for t in texts]
            report.chunks_contextualized += len(texts)
        self._embed(texts)
        report.chunks_embedded += len(texts)

        for chunk_id in new_ids:
            self._queue.enqueue(
                EXTRACT_CHUNK, {"chunk_id": chunk_id, "profile": source.extraction_profile}, dedupe_key=str(chunk_id)
            )
        report.extractions_queued += len(new_ids)

    def _embed(self, texts: list[ChunkText]) -> None:
        for start in range(0, len(texts), EMBED_BATCH):
            batch = texts[start : start + EMBED_BATCH]
            vectors = self._embedder.embed([embedding_text(t.heading, t.content, t.context) for t in batch])
            self._documents.store_chunk_embeddings(
                self._embedder.space, {t.id: v for t, v in zip(batch, vectors, strict=True)}
            )

    def backfill_embeddings(self, limit: int = 1000) -> int:
        """Embed chunks that have no vector in the current space: a new model (blue/green reindex) or a
        crash between storing chunks and their embeddings."""
        done = 0
        while done < limit:
            batch = self._documents.chunks_without_embedding(self._embedder.space, min(EMBED_BATCH, limit - done))
            if not batch:
                break
            self._embed(batch)
            done += len(batch)
        return done
