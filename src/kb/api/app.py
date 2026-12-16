"""HTTP API: hybrid search, graph expansion and paths, grounded answers, ontology, source sync, curation.
Every request is authenticated, scoped, rate limited per caller (docs/references/retrieval-api.md) and audited."""

import math
from collections.abc import Callable
from datetime import date
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from kb.api import schemas
from kb.api.auth import ADMIN, CURATE, READ, Authenticator, require
from kb.application.curation import CurationConflictError
from kb.application.guard import RateLimited
from kb.application.tenancy import set_tenant
from kb.application.webhooks import verify_webhook
from kb.application.worker import SYNC_SOURCE
from kb.bootstrap import Container
from kb.domain.model import Principal

PROBLEM = "application/problem+json"

Audit = Callable[..., None]


def _problem(status_code: int, title: str, detail: str) -> JSONResponse:
    return JSONResponse(
        {"type": "about:blank", "title": title, "status": status_code, "detail": detail},
        status_code=status_code,
        media_type=PROBLEM,
    )


def _error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ValueError)
    async def bad_request(_: Request, error: ValueError) -> JSONResponse:
        return _problem(400, "Invalid request", str(error))

    @app.exception_handler(RateLimited)
    async def too_many(_: Request, error: RateLimited) -> JSONResponse:
        response = _problem(429, "Too many requests", str(error))
        response.headers["Retry-After"] = str(max(1, math.ceil(error.retry_after)))
        return response

    @app.exception_handler(CurationConflictError)
    async def conflict(_: Request, error: CurationConflictError) -> JSONResponse:
        return _problem(409, "Conflict", str(error))

    @app.exception_handler(KeyError)
    async def not_found(_: Request, error: KeyError) -> JSONResponse:
        return _problem(404, "Not found", str(error.args[0] if error.args else error))

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, error: HTTPException) -> JSONResponse:
        response = _problem(error.status_code, "Request failed", str(error.detail))
        response.headers.update(error.headers or {})
        return response


def create_app(container: Container, authenticator: Authenticator | None = None) -> FastAPI:
    app = FastAPI(
        title="Knowledge base API",
        version="1.0.0",
        description="RAG and knowledge graph over PostgreSQL (pgvector + Apache AGE), driven by the domain ontology.",
    )
    app.state.authenticator = authenticator or Authenticator(container.settings)
    _error_handlers(app)

    def limited(scope: str, group: str) -> Any:
        """Scope check, then the caller's rate limit for the endpoint group (429 with Retry-After)."""

        async def admit(principal: Annotated[Principal, require(scope)]) -> Principal:
            # Set in the request's context, so the (threadpool) endpoint and every query run in this tenant.
            set_tenant(principal.tenant)
            await run_in_threadpool(container.guard.admit, f"{principal.tenant}/{principal.subject}", group)
            return principal

        return Depends(admit)

    def audit(subject: str, action: str, target: str = "", query: str | None = None) -> None:
        container.guard.audit(subject, action, target, query)

    reader = Annotated[Principal, limited(READ, "read")]
    asker = Annotated[Principal, limited(READ, "answer")]
    admin = Annotated[Principal, limited(ADMIN, "write")]

    @app.get("/healthz/live", tags=["health"])
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/healthz/ready", tags=["health"])
    def ready() -> JSONResponse:
        healthy = container.database.ping()
        return JSONResponse({"status": "ok" if healthy else "unavailable"}, status_code=200 if healthy else 503)

    @app.post("/api/search", tags=["search"])
    def search(body: schemas.SearchRequest, principal: reader) -> list[schemas.Hit]:
        """Hybrid search: full-text (with ontology synonyms) and vector rankings fused with RRF."""
        audit(principal.subject, "search", query=body.query)
        return [schemas.Hit.of(h) for h in container.search.hybrid(body.query, principal, body.k)]

    @app.post("/api/graph/expand", tags=["graph"])
    def expand(body: schemas.ExpandRequest, principal: reader) -> schemas.SubgraphResponse:
        """Entities and relations around the question's entities (or the given ones), with evidence."""
        audit(principal.subject, "expand", ",".join(map(str, body.entity_ids)), body.query or None)
        graph = container.search.expand(
            principal, body.query, body.entity_ids, body.hops, body.relations, body.limit, body.as_of
        )
        return schemas.SubgraphResponse.of(graph)

    @app.get("/api/graph/paths", tags=["graph"])
    def paths(
        principal: reader,
        source: Annotated[int, Query(alias="from")],
        target: Annotated[int, Query(alias="to")],
        max_hops: Annotated[int, Query(ge=1, le=3)] = 3,
        as_of: date | None = None,
    ) -> list[schemas.SubgraphResponse]:
        """How two entities are connected, shortest paths first (with `as_of`: only relations valid that day)."""
        audit(principal.subject, "paths", f"{source}->{target}")
        found = container.search.paths(principal, source, target, max_hops, as_of)
        return [schemas.SubgraphResponse.of(g) for g in found]

    @app.post("/api/answer", tags=["answer"])
    def answer(body: schemas.AnswerRequest, principal: asker) -> schemas.AnswerResponse:
        """Answer grounded in the knowledge base; `grounded` is false when no cited source supports it."""
        audit(principal.subject, "answer", body.mode, body.question)
        return schemas.AnswerResponse.of(container.answering.answer(body.question, principal, body.mode))

    @app.get("/api/ontology", tags=["ontology"])
    def ontology(_: reader) -> schemas.OntologyResponse:
        return schemas.OntologyResponse.of(container.ontology)

    @app.post("/api/sources/{source_id}/sync", tags=["sources"], status_code=status.HTTP_202_ACCEPTED)
    def sync(source_id: str, principal: admin) -> schemas.SyncAccepted:
        """Queue a sync of one source (the worker processes it)."""
        if source_id not in {s.id for s in container.sources.sources}:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown source {source_id}")
        audit(principal.subject, "sync", source_id)
        container.queue.enqueue(SYNC_SOURCE, {"source_id": source_id}, dedupe_key=source_id)
        return schemas.SyncAccepted(source_id=source_id)

    _webhook_route(app, container, audit)
    _curation_routes(app, container, Annotated[Principal, limited(CURATE, "write")], audit)
    return app


def _curation_routes(app: FastAPI, container: Container, curator: Any, audit: Audit) -> None:
    @app.get("/api/curation/rejected-facts", tags=["curation"])
    def rejected_facts(
        _: curator,
        status_filter: Annotated[str, Query(alias="status", pattern="^(open|accepted|dismissed)$")] = "open",
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> list[schemas.RejectedFactItem]:
        """Facts the ontology rejected at extraction, for review."""
        found = container.curation.rejected_facts(status_filter, limit, offset)
        return [schemas.RejectedFactItem.of(f) for f in found]

    @app.post("/api/curation/rejected-facts/{fact_id}/accept", tags=["curation"])
    def accept_fact(fact_id: int, principal: curator) -> schemas.AcceptedFact:
        """Store the fact if the current ontology allows it (409 with the reasons otherwise)."""
        audit(principal.subject, "accept_fact", str(fact_id))
        entities, relations = container.curation.accept(fact_id, principal.subject)
        return schemas.AcceptedFact(entities=entities, relations=relations)

    @app.post("/api/curation/rejected-facts/{fact_id}/dismiss", tags=["curation"], status_code=204)
    def dismiss_fact(fact_id: int, principal: curator) -> None:
        audit(principal.subject, "dismiss_fact", str(fact_id))
        container.curation.dismiss(fact_id, principal.subject)

    @app.get("/api/curation/merge-candidates", tags=["curation"])
    def merge_candidates(
        _: curator,
        status_filter: Annotated[str, Query(alias="status", pattern="^(open|rejected)$")] = "open",
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> list[schemas.MergeCandidateItem]:
        """Entities that may be the same thing under two names, highest score first."""
        found = container.resolution.candidates(status_filter, limit, offset)
        return [schemas.MergeCandidateItem.of(c) for c in found]

    @app.post("/api/curation/merge-candidates/{candidate_id}/merge", tags=["curation"])
    def merge(candidate_id: int, principal: curator) -> schemas.MergeResult:
        audit(principal.subject, "merge", str(candidate_id))
        outcome = container.curation.merge(candidate_id, principal.subject)
        return schemas.MergeResult(
            moved_relation_ids=list(outcome.moved_relation_ids),
            removed_relation_ids=list(outcome.removed_relation_ids),
        )

    @app.post("/api/curation/merge-candidates/{candidate_id}/reject", tags=["curation"], status_code=204)
    def reject_merge(candidate_id: int, principal: curator) -> None:
        audit(principal.subject, "reject_merge", str(candidate_id))
        container.curation.reject_merge(candidate_id, principal.subject)


def _webhook_route(app: FastAPI, container: Container, audit: Audit) -> None:
    @app.post("/api/sources/{source_id}/webhook", tags=["sources"], status_code=status.HTTP_202_ACCEPTED)
    async def webhook(source_id: str, request: Request) -> schemas.SyncAccepted:
        """Push from the source system (GitHub, GitLab, Confluence): a signed request queues a sync. Only for
        sources with `webhook: true`; authenticated by the signature (WEBHOOK_SECRET), not a bearer token."""
        source = next((s for s in container.sources.sources if s.id == source_id and s.webhook), None)
        if source is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"no webhook for source {source_id}")
        set_tenant(source.tenant)
        body = await request.body()
        secret = container.settings.webhook_secret.get_secret_value()
        if not verify_webhook(secret, body, {k.lower(): v for k, v in request.headers.items()}):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid webhook signature")
        caller = f"webhook:{source_id}"
        await run_in_threadpool(container.guard.admit, caller, "write")
        await run_in_threadpool(audit, caller, "webhook", source_id)
        await run_in_threadpool(container.queue.enqueue, SYNC_SOURCE, {"source_id": source_id}, source_id)
        return schemas.SyncAccepted(source_id=source_id)
