-- Communities of the knowledge graph (docs/references/retrieval-api.md, Global questions): detected by the
-- worker, summarized once per distinct set of facts (`key`), shown only to callers who can read a proving chunk
-- of every fact (`proofs[i]` proves `relation_ids[i]`).
CREATE TABLE community (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    level smallint NOT NULL,
    key text NOT NULL,
    title text NOT NULL,
    summary text NOT NULL,
    entity_ids bigint[] NOT NULL,
    relation_ids bigint[] NOT NULL,
    proofs jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (level, key)
);
