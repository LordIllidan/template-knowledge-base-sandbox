"""Background work: scheduled source syncs and the job queue (extraction per chunk). Jobs are idempotent, so
a retry after a crash repeats work without duplicating facts."""

import logging
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any

from kb.application.communities import CommunityService
from kb.application.extraction import ExtractionService
from kb.application.ingestion import EXTRACT_CHUNK, IngestionService
from kb.application.ports import Clock, DocumentStore, JobQueue
from kb.application.resolution import EntityResolutionService
from kb.application.sources import SourcesConfig
from kb.application.tenancy import ALL_TENANTS, DEFAULT_TENANT, tenant_scope

log = logging.getLogger(__name__)

SYNC_SOURCE = "sync_source"
FIND_MERGE_CANDIDATES = "find_merge_candidates"
DETECT_COMMUNITIES = "detect_communities"
PRUNE_AUDIT = "prune_audit"


class Worker:
    def __init__(
        self,
        queue: JobQueue,
        documents: DocumentStore,
        sources: SourcesConfig,
        ingestion: IngestionService,
        extraction: ExtractionService,
        clock: Clock,
        resolution: EntityResolutionService | None = None,
        resolution_minutes: int | None = None,
        communities: CommunityService | None = None,
        community_minutes: int | None = None,
        prune_audit: Callable[[], int] | None = None,
    ) -> None:
        self._queue = queue
        self._documents = documents
        self._sources = sources
        self._ingestion = ingestion
        self._extraction = extraction
        self._clock = clock
        self._resolution = resolution
        self._resolution_minutes = resolution_minutes
        self._periodic = [
            (kind, minutes)
            for kind, service, minutes in [
                (FIND_MERGE_CANDIDATES, resolution, resolution_minutes),
                (DETECT_COMMUNITIES, communities, community_minutes),
                (PRUNE_AUDIT, prune_audit, 24 * 60),
            ]
            if service is not None and minutes is not None
        ]
        self._communities = communities
        self._prune_audit = prune_audit

    def schedule_due_sources(self) -> list[str]:
        """Queue a sync for every enabled source whose interval has passed since the last queued sync (in the
        source's tenant), and the periodic maintenance jobs of every tenant."""
        due: list[str] = []
        now = self._clock.now()
        for source in self._sources.sources:
            if not source.enabled or source.schedule_minutes is None:
                continue
            with tenant_scope(source.tenant):
                last = self._queue.last_enqueued(SYNC_SOURCE, source.id)
                if last is None or now - last >= timedelta(minutes=source.schedule_minutes):
                    self._queue.enqueue(SYNC_SOURCE, {"source_id": source.id}, dedupe_key=source.id)
                    due.append(source.id)
        for kind, minutes in self._periodic:
            # Audit retention runs once for all tenants; the rest per tenant.
            tenants = [DEFAULT_TENANT] if kind == PRUNE_AUDIT else self._sources.tenants
            for tenant in tenants:
                with tenant_scope(tenant):
                    last = self._queue.last_enqueued(kind, "all")
                    if last is None or now - last >= timedelta(minutes=minutes):
                        self._queue.enqueue(kind, {}, dedupe_key="all")
                        due.append(kind)
        return due

    def backfill(self, limit: int = 500) -> tuple[int, int]:
        """Repair what an interrupted run or a new model/extractor version left behind, in every tenant: chunks
        without an embedding in the current space, and chunks not extracted by the current extractor."""
        embedded = queued = 0
        profiles = {(s.tenant, s.id): s.extraction_profile for s in self._sources.sources}
        for tenant in self._sources.tenants:
            with tenant_scope(tenant):
                embedded += self._ingestion.backfill_embeddings(limit)
                missing = self._documents.chunks_not_extracted(self._extraction.extractor, limit)
                for chunk_id, source_id in missing:
                    payload = {"chunk_id": chunk_id, "profile": profiles.get((tenant, source_id), "default")}
                    self._queue.enqueue(EXTRACT_CHUNK, payload, dedupe_key=str(chunk_id))
                queued += len(missing)
        return embedded, queued

    def run_once(self) -> bool:
        """Process one job (of any tenant, inside that tenant); False when the queue is empty."""
        job = self._queue.claim()
        if job is None:
            return False
        with tenant_scope(ALL_TENANTS if job.kind == PRUNE_AUDIT else job.tenant):
            try:
                self._run(job.kind, job.payload, job.tenant)
            except Exception as error:
                log.exception("job %s (%s) failed", job.id, job.kind)
                with tenant_scope(job.tenant):
                    self._queue.fail(job.id, f"{type(error).__name__}: {error}")
            else:
                with tenant_scope(job.tenant):
                    self._queue.complete(job.id)
        return True

    def _run(self, kind: str, payload: Mapping[str, Any], tenant: str) -> None:
        if kind == SYNC_SOURCE:
            source = self._sources.source(str(payload["source_id"]))
            if source.tenant != tenant:
                raise ValueError(f"source {source.id} belongs to tenant {source.tenant}, not {tenant}")
            self._ingestion.sync_source(source)
        elif kind == FIND_MERGE_CANDIDATES and self._resolution is not None:
            self._resolution.find_candidates()
        elif kind == DETECT_COMMUNITIES and self._communities is not None:
            self._communities.refresh()
        elif kind == PRUNE_AUDIT and self._prune_audit is not None:
            log.info("audit events pruned: %d", self._prune_audit())
        elif kind == EXTRACT_CHUNK:
            self._extraction.extract_chunk(int(payload["chunk_id"]), str(payload.get("profile", "default")))
        else:
            raise ValueError(f"unknown job kind {kind}")
