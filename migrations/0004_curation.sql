-- Curation (docs/references/curation.md): rejected facts keep the extraction that produced them, so a
-- curator can accept one once the ontology allows it; every curator decision is logged.
ALTER TABLE rejected_fact ADD COLUMN fact jsonb NOT NULL DEFAULT '{}';
ALTER TABLE rejected_fact ADD COLUMN status text NOT NULL DEFAULT 'open'
    CHECK (status IN ('open', 'accepted', 'dismissed'));
ALTER TABLE rejected_fact ADD COLUMN decided_by text;
CREATE INDEX rejected_fact_open ON rejected_fact (created_at) WHERE status = 'open';

CREATE TABLE curation_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    curator text NOT NULL,
    action text NOT NULL,
    target text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX curation_log_created ON curation_log (created_at);
