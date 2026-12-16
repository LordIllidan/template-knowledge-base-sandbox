# 0001: One PostgreSQL for documents, vectors and graph; tables as truth, Apache AGE as projection

Status: accepted (template default)

## Context

A knowledge base for RAG and knowledge graphs needs full-text search, vector search and graph traversals,
kept consistent while documents change, with per-document access control. Separate stores (a vector
database, a graph database, a search engine) need synchronization, three backup stories and three places
to enforce ACLs.

## Decision

- PostgreSQL 18 with pgvector (`halfvec`, HNSW, iterative scans) and full-text search for retrieval.
- Entities, relations and their evidence live in ordinary tables (constraints, migrations, ACL joins).
- Apache AGE holds a projection (`Entity {key}`, `Relation {key, type}`) used only for variable-length
  traversals in Cypher; it is updated with the tables and can be rebuilt from them (`kb graph-rebuild`).
- The ontology (OWL + SKOS + SHACL in Turtle) lives in git, not in the database.

## Consequences

- One transaction boundary, one backup, one place for ACLs; extensions must be available (AGE needs
  `shared_preload_libraries`, offered e.g. by Azure Database for PostgreSQL; self-hosted via docker/postgres).
- AGE upgrades or loss of the projection are recoverable from the tables.
- Ontology changes need no graph DDL (labels are not per class).
- SQL/PGQ (`GRAPH_TABLE`) was committed to and reverted from PostgreSQL 19 (2026); when it ships, graph
  queries can move to it over the same tables and AGE can be dropped.
- Very large graphs (billions of edges) or heavy graph analytics would justify a dedicated graph engine;
  revisit then.
