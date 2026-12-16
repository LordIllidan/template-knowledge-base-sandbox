-- Multi-tenancy (docs/references/tenancy.md): every row belongs to a tenant, and row level security limits
-- every query to the tenant of the transaction (`app.tenant`, set by kb.infrastructure.db for each
-- transaction). FORCE makes the policies apply to the owning role the application connects as. Existing rows
-- belong to the tenant 'default' (single-tenant deployments never notice the difference).
-- '*' (kb.application.tenancy.ALL_TENANTS) may read and change every tenant's rows (maintenance) but cannot
-- create rows without a concrete tenant.

CREATE FUNCTION kb_tenant() RETURNS text LANGUAGE sql STABLE AS $$ SELECT current_setting('app.tenant', true) $$;

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'source', 'document', 'chunk', 'chunk_embedding', 'entity', 'entity_embedding', 'relation', 'evidence',
        'extraction_run', 'rejected_fact', 'job', 'entity_alias', 'entity_merge_candidate', 'entity_merge_log',
        'curation_log', 'community', 'audit_event'
    ] LOOP
        EXECUTE format('ALTER TABLE %I ADD COLUMN tenant_id text NOT NULL DEFAULT %L', t, 'default');
        EXECUTE format('ALTER TABLE %I ALTER COLUMN tenant_id SET DEFAULT kb_tenant()', t);
        EXECUTE format('ALTER TABLE %I ADD CHECK (tenant_id <> %L)', t, '*');
        EXECUTE format('CREATE INDEX ON %I (tenant_id)', t);
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I USING (tenant_id = kb_tenant() OR kb_tenant() = %L) '
            'WITH CHECK (tenant_id = kb_tenant() OR (kb_tenant() = %L AND tenant_id <> %L))',
            t, '*', '*', '*'
        );
    END LOOP;
END $$;

-- Natural keys are unique per tenant.
ALTER TABLE document DROP CONSTRAINT document_source_id_fkey;
ALTER TABLE source DROP CONSTRAINT source_pkey;
ALTER TABLE source ADD PRIMARY KEY (tenant_id, id);
ALTER TABLE document ADD FOREIGN KEY (tenant_id, source_id) REFERENCES source (tenant_id, id);
ALTER TABLE document DROP CONSTRAINT document_source_id_uri_key;
ALTER TABLE document ADD UNIQUE (tenant_id, source_id, uri);
ALTER TABLE entity DROP CONSTRAINT entity_class_iri_normalized_key;
ALTER TABLE entity ADD UNIQUE (tenant_id, class_iri, normalized);
DROP INDEX entity_concept;
CREATE UNIQUE INDEX entity_concept ON entity (tenant_id, class_iri, concept_iri) WHERE concept_iri IS NOT NULL;
ALTER TABLE entity_alias DROP CONSTRAINT entity_alias_pkey;
ALTER TABLE entity_alias ADD PRIMARY KEY (tenant_id, class_iri, normalized);
ALTER TABLE community DROP CONSTRAINT community_level_key_key;
ALTER TABLE community ADD UNIQUE (tenant_id, level, key);
DROP INDEX job_dedupe;
CREATE UNIQUE INDEX job_dedupe ON job (tenant_id, kind, dedupe_key)
    WHERE status IN ('queued', 'running') AND dedupe_key IS NOT NULL;
