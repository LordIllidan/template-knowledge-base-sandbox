# Architecture

```mermaid
flowchart TB
  subgraph Delivery
    API[kb.api: FastAPI] --- MCP[kb.mcp_server: MCP tools] --- CLI[kb.cli: serve, worker, sync, eval]
  end
  Boot[kb.bootstrap: composition root]
  subgraph Application[kb.application: use cases + ports]
    ING[IngestionService] --- EXT[ExtractionService] --- SRCH[SearchService] --- ANS[AnsweringService] --- EV[EvaluationService] --- W[Worker]
  end
  subgraph Domain[kb.domain: pure rules]
    ONT[Ontology: check, lint, SKOS] --- TXT[text: chunking, hashes, terms] --- FUS[RRF fusion] --- MET[metrics]
  end
  subgraph Infrastructure[kb.infrastructure: adapters]
    PG[PostgresStore] --- AGE[AgeGraphIndex] --- Q[PostgresJobQueue] --- LLM[Claude / recorded] --- EMB[embedders] --- CON[connectors, parsers] --- RDF[RDF + SHACL]
  end
  Delivery --> Boot --> Application --> Domain
  Boot --> Infrastructure --> Application
```

Dependencies point inwards: `domain` imports only the standard library; `application` adds pydantic (for
configuration models) and defines the ports it needs (`application/ports.py`); `infrastructure` implements
them; `api`, `mcp_server` and `cli` call use cases through the container built in `bootstrap.py`, the only
place that chooses adapters. Each external system has exactly one adapter module (Anthropic -> `llm.py`,
PostgreSQL -> `postgres.py`/`graph.py`/`queue.py`, RDF -> `ontology_rdf.py`). `tests/architecture/` enforces
all of this.

## Data model (migrations/0001_knowledge_base.sql)

| Table | Holds | Notes |
|---|---|---|
| `source`, `document` | sources from `sources.yaml`, one row per item (URI), ACL groups, content hash | tombstoned when a source no longer lists the item |
| `chunk` | heading path + text, content hash, generated `tsvector` (headings weighted A) | reused when unchanged; deleting cascades evidence |
| `embedding_space`, `chunk_embedding`, `entity_embedding` | `halfvec` per space (model + dimension) | partial HNSW index per space, created on first use |
| `entity`, `relation` | class IRI + normalized name (+ SKOS concept), typed relations | unique per class/name and per (type, subject, object) |
| `evidence`, `extraction_run` | which chunk proves which entity/relation, by which extractor version | facts without evidence are pruned |
| `rejected_fact` | extractions the ontology refused, with the reason | human review: a missing class or relation? |
| `job` | queue (`FOR UPDATE SKIP LOCKED`), dedupe keys, backoff, `dead` after 5 attempts | no broker needed |
| AGE graph `knowledge` | `Entity {key}` vertices, `Relation {key, type}` edges | projection of the tables; `kb graph-rebuild` |

Why tables first and AGE as a projection (docs/decisions/0001): backups, migrations, constraints and ACL
joins work on plain tables; AGE adds variable-length traversals in Cypher. Ontology changes need no graph
DDL (one vertex and one edge label). SQL/PGQ (`GRAPH_TABLE`) was pulled from PostgreSQL 19; once it ships,
it can run directly on these tables.

## Flows

- **Ingestion** (`IngestionService.sync_source`): connector -> parser (Markdown) -> document hash (skip if
  unchanged) -> chunking by headings -> chunk diff by hash (reuse, insert, delete) -> embeddings for new
  chunks -> `extract_chunk` jobs. Removed items are tombstoned; facts only they proved are pruned from the
  tables and the graph. An empty listing deletes nothing.
- **Extraction** (`ExtractionService.extract_chunk`): language model with a JSON schema built from the
  ontology profile -> `Ontology.check` (known classes and relations, domain/range, symmetric relations) ->
  SKOS normalization (one entity per concept) -> relations + evidence -> AGE projection -> entity embeddings.
- **Search** (`SearchService`): `hybrid` = full-text (content words + SKOS synonyms and narrower concepts,
  OR-ed phrases) and vector (HNSW with iterative scan) fused by reciprocal rank; `expand` = seed entities
  (labels, vectors) -> k hops in AGE -> relations with visible evidence; `paths` = chains between two entities.
- **Answers** (`AnsweringService`): hybrid hits + graph evidence as numbered sources -> model -> accepted
  only if it cites sources it was given.

## Extension points

| Need | Where |
|---|---|
| New entity type or relation | `ontology/core.ttl` (+ `shapes.ttl`, eval cases); skill `extend-ontology` |
| Synonyms, controlled vocabulary | `ontology/concepts.ttl` (SKOS) |
| New source | `sources.yaml`; a new kind of source = a `Connector` in `infrastructure/connectors.py` (skill `add-source`) |
| Richer document formats | a `Parser` (e.g. docling for scans, tables, Office) |
| Embedding model | `EMBEDDING_PROVIDER=openai` + `EMBEDDING_*`, new `EMBEDDING_SPACE` name |
| Language model | `LLM_PROVIDER=claude` + `LLM_*_MODEL`; another provider = a `LanguageModel` adapter |
| Reranking | a step in `SearchService.hybrid` after fusion (port + adapter) |
