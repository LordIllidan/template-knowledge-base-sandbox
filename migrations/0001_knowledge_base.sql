-- Knowledge base schema. Tables are the source of truth; the Apache AGE graph "knowledge" is a projection of
-- entity and relation ids for traversals (rebuilt from the tables with `kb graph-rebuild`).
-- Requires PostgreSQL 18 with pgvector and Apache AGE, and `shared_preload_libraries = 'age'`.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS age;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS unaccent;

-- Full-text configuration without stemming but accent-insensitive (PostgreSQL has no Polish stemmer built in;
-- vector search covers inflection). Change to a language configuration if the corpus needs it.
CREATE TEXT SEARCH CONFIGURATION public.kb_text (COPY = pg_catalog.simple);
ALTER TEXT SEARCH CONFIGURATION public.kb_text
    ALTER MAPPING FOR hword, hword_part, word WITH public.unaccent, pg_catalog.simple;

CREATE TABLE source (
    id text PRIMARY KEY,
    connector text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE document (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id text NOT NULL REFERENCES source (id),
    uri text NOT NULL,
    title text NOT NULL,
    content_hash text NOT NULL DEFAULT '',
    acl text[] NOT NULL DEFAULT '{}',
    metadata jsonb NOT NULL DEFAULT '{}',
    version integer NOT NULL DEFAULT 1,
    updated_at timestamptz NOT NULL DEFAULT now(),
    deleted_at timestamptz,
    UNIQUE (source_id, uri)
);
CREATE INDEX document_acl ON document USING gin (acl);

CREATE TABLE chunk (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id bigint NOT NULL REFERENCES document (id) ON DELETE CASCADE,
    ordinal integer NOT NULL,
    heading text NOT NULL DEFAULT '',
    content text NOT NULL,
    content_hash text NOT NULL,
    tsv tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('public.kb_text', heading), 'A') || setweight(to_tsvector('public.kb_text', content), 'B')
    ) STORED
);
CREATE INDEX chunk_document ON chunk (document_id, ordinal);
CREATE INDEX chunk_tsv ON chunk USING gin (tsv);

-- One row per embedding model + dimension. HNSW indexes are partial per space (created by the application
-- when a space is first used), so a new model is indexed side by side and switched to when complete.
CREATE TABLE embedding_space (
    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE,
    model text NOT NULL,
    dimensions integer NOT NULL CHECK (dimensions BETWEEN 1 AND 4000),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE chunk_embedding (
    chunk_id bigint NOT NULL REFERENCES chunk (id) ON DELETE CASCADE,
    space_id integer NOT NULL REFERENCES embedding_space (id) ON DELETE CASCADE,
    embedding halfvec NOT NULL,
    PRIMARY KEY (chunk_id, space_id)
);

CREATE TABLE entity (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    class_iri text NOT NULL,
    name text NOT NULL,
    normalized text NOT NULL,
    concept_iri text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (class_iri, normalized)
);
CREATE UNIQUE INDEX entity_concept ON entity (class_iri, concept_iri) WHERE concept_iri IS NOT NULL;
CREATE INDEX entity_normalized_trgm ON entity USING gin (normalized gin_trgm_ops);

CREATE TABLE entity_embedding (
    entity_id bigint NOT NULL REFERENCES entity (id) ON DELETE CASCADE,
    space_id integer NOT NULL REFERENCES embedding_space (id) ON DELETE CASCADE,
    embedding halfvec NOT NULL,
    PRIMARY KEY (entity_id, space_id)
);

CREATE TABLE relation (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    relation_iri text NOT NULL,
    subject_id bigint NOT NULL REFERENCES entity (id) ON DELETE CASCADE,
    object_id bigint NOT NULL REFERENCES entity (id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (relation_iri, subject_id, object_id)
);
CREATE INDEX relation_object ON relation (object_id);

-- Provenance: every entity and relation is proven by chunks. Deleting a chunk deletes its evidence; facts
-- without evidence are pruned, so the graph follows the documents.
CREATE TABLE evidence (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chunk_id bigint NOT NULL REFERENCES chunk (id) ON DELETE CASCADE,
    extractor text NOT NULL,
    entity_id bigint REFERENCES entity (id) ON DELETE CASCADE,
    relation_id bigint REFERENCES relation (id) ON DELETE CASCADE,
    CHECK (num_nonnulls(entity_id, relation_id) = 1)
);
CREATE UNIQUE INDEX evidence_entity_unique ON evidence (chunk_id, extractor, entity_id) WHERE entity_id IS NOT NULL;
CREATE UNIQUE INDEX evidence_relation_unique ON evidence (chunk_id, extractor, relation_id) WHERE relation_id IS NOT NULL;
CREATE INDEX evidence_entity ON evidence (entity_id);
CREATE INDEX evidence_relation ON evidence (relation_id);

CREATE TABLE extraction_run (
    chunk_id bigint NOT NULL REFERENCES chunk (id) ON DELETE CASCADE,
    extractor text NOT NULL,
    extracted_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (chunk_id, extractor)
);

-- Facts the ontology rejected, for human review (they may reveal a missing class or relation).
CREATE TABLE rejected_fact (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chunk_id bigint NOT NULL REFERENCES chunk (id) ON DELETE CASCADE,
    extractor text NOT NULL,
    item text NOT NULL,
    reason text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    reviewed_at timestamptz
);

CREATE TABLE job (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind text NOT NULL,
    payload jsonb NOT NULL,
    dedupe_key text,
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'dead')),
    attempts integer NOT NULL DEFAULT 0,
    run_after timestamptz NOT NULL DEFAULT now(),
    locked_at timestamptz,
    last_error text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX job_ready ON job (run_after) WHERE status = 'queued';
CREATE UNIQUE INDEX job_dedupe ON job (kind, dedupe_key) WHERE status IN ('queued', 'running') AND dedupe_key IS NOT NULL;
CREATE INDEX job_history ON job (kind, dedupe_key, created_at DESC);

-- Property graph: one vertex label and one edge label; the class and relation type stay in the tables
-- (and `type` on edges for typed traversals), so ontology changes never need graph DDL.
SELECT ag_catalog.create_graph('knowledge');
SELECT ag_catalog.create_vlabel('knowledge', 'Entity');
SELECT ag_catalog.create_elabel('knowledge', 'Relation');
CREATE INDEX entity_vertex_properties ON knowledge."Entity" USING gin (properties);
CREATE INDEX relation_edge_properties ON knowledge."Relation" USING gin (properties);
