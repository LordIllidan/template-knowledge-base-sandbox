"""MCP server (stdio): the knowledge base as tools for agents. The caller's ACL groups come from MCP_GROUPS
(comma-separated), set by whoever launches the server for a given agent."""

import os
from datetime import date
from typing import Any, Literal

from mcp.server import MCPServer

from kb.application.tenancy import set_tenant
from kb.bootstrap import Container
from kb.domain.model import Principal, SearchHit, Subgraph
from kb.domain.ontology import local_name


def _hit(hit: SearchHit) -> dict[str, Any]:
    return {
        "chunk_id": hit.chunk_id,
        "document": hit.document_uri,
        "title": hit.title,
        "section": hit.heading,
        "text": hit.content,
    }


def _subgraph(container: Container, graph: Subgraph) -> dict[str, Any]:
    names = {e.id: e.name for e in graph.entities}
    return {
        "entities": [{"id": e.id, "name": e.name, "type": local_name(e.class_iri)} for e in graph.entities],
        "facts": [
            {
                "subject": names.get(r.subject_id, r.subject_id),
                "relation": container.ontology.label(r.relation_iri),
                "object": names.get(r.object_id, r.object_id),
                "evidence": list(r.evidence_chunk_ids),
                **({"valid_from": r.valid_from.isoformat()} if r.valid_from else {}),
                **({"valid_to": r.valid_to.isoformat()} if r.valid_to else {}),
            }
            for r in graph.relations
        ],
        "evidence": [_hit(h) for h in graph.evidence],
    }


def create_server(container: Container) -> MCPServer:
    server: MCPServer = MCPServer(
        "knowledge-base",
        instructions="Search the organization's knowledge base and its knowledge graph; cite the returned sources.",
    )
    groups = frozenset(g.strip() for g in os.environ.get("MCP_GROUPS", "").split(",") if g.strip())
    # MCP_TENANT: the tenant this server reads (stdio: one user, one tenant).
    principal = Principal("mcp", groups, frozenset({"kb.read"}), os.environ.get("MCP_TENANT", "default"))
    set_tenant(principal.tenant)  # one process, one tenant: tools run in this context

    @server.tool()
    def search(query: str, k: int = 8) -> list[dict[str, Any]]:
        """Search the knowledge base (full-text + semantic). Returns text fragments with their source."""
        return [_hit(h) for h in container.search.hybrid(query, principal, min(max(k, 1), 30))]

    @server.tool()
    def expand_entity(
        query: str = "", entity_ids: list[int] | None = None, hops: int = 2, as_of: str = ""
    ) -> dict[str, Any]:
        """Facts around the entities named in `query` (or the given entity ids), up to `hops` relations away,
        each with the fragments that prove it. `as_of` (YYYY-MM-DD): only relations valid on that day."""
        day = date.fromisoformat(as_of) if as_of else None
        graph = container.search.expand(principal, query, entity_ids or [], min(max(hops, 1), 3), as_of=day)
        return _subgraph(container, graph)

    @server.tool()
    def path_between(from_entity_id: int, to_entity_id: int, max_hops: int = 3) -> list[dict[str, Any]]:
        """How two entities are connected (shortest chains of facts first)."""
        return [
            _subgraph(container, g) for g in container.search.paths(principal, from_entity_id, to_entity_id, max_hops)
        ]

    @server.tool()
    def answer(question: str, mode: str = "auto") -> dict[str, Any]:
        """Answer from the knowledge base with citations; `grounded` is false when the sources do not support it.
        mode: local (specific questions), global (overviews, from graph community summaries) or auto."""
        chosen: Literal["local", "global", "auto"] = (
            "local" if mode == "local" else "global" if mode == "global" else "auto"
        )
        result = container.answering.answer(question, principal, chosen)
        return {"answer": result.text, "grounded": result.grounded, "citations": [_hit(h) for h in result.citations]}

    @server.tool()
    def ontology() -> dict[str, Any]:
        """Entity types and relation types of this knowledge base (what can be asked about)."""
        o = container.ontology
        return {
            "types": {local_name(c.iri): c.definition for c in o.classes.values()},
            "relations": {
                local_name(r.iri): f"{local_name(r.domain)} -> {local_name(r.range)}: {r.definition}"
                for r in o.relations.values()
            },
        }

    @server.tool()
    def curation_queue(limit: int = 20) -> dict[str, Any]:
        """Open review items: facts the ontology rejected and entities that may be duplicates. Read-only:
        propose decisions to a human curator (API scope kb.curate); do not try to apply them."""
        queue = container.curation.queue(min(max(limit, 1), 100))
        return {
            "rejected_facts": [
                {"id": f.id, "item": f.item, "reason": f.reason, "chunk_id": f.chunk_id} for f in queue.rejected_facts
            ],
            "merge_candidates": [
                {
                    "id": c.id,
                    "entity": c.entity.name,
                    "target": c.target.name,
                    "class": local_name(c.target.class_iri),
                    "score": round(c.score, 3),
                    "reason": c.reason,
                }
                for c in queue.merge_candidates
            ],
        }

    return server
