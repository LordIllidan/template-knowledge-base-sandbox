-- Entity resolution (docs/references/entity-resolution.md): candidates for "the same thing under two names",
-- decided by a curator (or auto-merged above a configured score), merges logged.

-- Names an entity was also known as (merged entities). Extraction resolves an alias to its entity, so a merged
-- name never comes back as a separate entity.
CREATE TABLE entity_alias (
    entity_id bigint NOT NULL REFERENCES entity (id) ON DELETE CASCADE,
    class_iri text NOT NULL,
    name text NOT NULL,
    normalized text NOT NULL,
    PRIMARY KEY (class_iri, normalized)
);
CREATE INDEX entity_alias_entity ON entity_alias (entity_id);

-- A proposed merge of `entity_id` into `target_id` (the older entity: target_id < entity_id). A rejected pair
-- stays, so it is not proposed again; rows of merged entities go with them (the log keeps the history).
CREATE TABLE entity_merge_candidate (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entity_id bigint NOT NULL REFERENCES entity (id) ON DELETE CASCADE,
    target_id bigint NOT NULL REFERENCES entity (id) ON DELETE CASCADE,
    score real NOT NULL,
    reason text NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'rejected')),
    decided_by text,
    decided_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (target_id < entity_id),
    UNIQUE (entity_id, target_id)
);
CREATE INDEX entity_merge_candidate_open ON entity_merge_candidate (score DESC) WHERE status = 'open';

CREATE TABLE entity_merge_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    merged_id bigint NOT NULL,
    merged_name text NOT NULL,
    target_id bigint REFERENCES entity (id) ON DELETE SET NULL,
    target_name text NOT NULL,
    class_iri text NOT NULL,
    moved_relations integer NOT NULL,
    collapsed_relations integer NOT NULL,
    decided_by text NOT NULL,
    merged_at timestamptz NOT NULL DEFAULT now()
);
