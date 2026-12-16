-- The role the application works as (DATABASE_ROLE=kb_app; kb.infrastructure.db sets it per transaction).
-- Row level security (0009) does not apply to superusers or BYPASSRLS roles, and the user that owns and
-- migrates the schema is often one of them (the local container, many installations). kb_app has data access
-- only, so tenant isolation holds whatever user connects. Migrations and index DDL run as the owner.
-- Creating a role needs CREATEROLE: where the migrating user lacks it, an administrator creates kb_app once
-- (docs/references/tenancy.md) and this migration only grants.
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'kb_app') THEN
        BEGIN
            CREATE ROLE kb_app NOLOGIN NOBYPASSRLS;
        EXCEPTION WHEN insufficient_privilege THEN
            RAISE NOTICE 'role kb_app not created (no CREATEROLE): create it, then grant it to %', current_user;
            RETURN;
        END;
    END IF;
    -- A non-superuser owner must be a member to SET ROLE kb_app.
    EXECUTE format('GRANT kb_app TO %I', current_user);
    GRANT USAGE ON SCHEMA public TO kb_app;
    GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO kb_app;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO kb_app;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO kb_app;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO kb_app;
    -- Apache AGE: the catalog (read; graph-rebuild repairs oids after a restore) and the graph's label tables.
    GRANT USAGE ON SCHEMA ag_catalog TO kb_app;
    GRANT SELECT ON ALL TABLES IN SCHEMA ag_catalog TO kb_app;
    GRANT UPDATE ON ag_catalog.ag_graph, ag_catalog.ag_label TO kb_app;
    GRANT USAGE, CREATE ON SCHEMA knowledge TO kb_app;
    GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA knowledge TO kb_app;
    GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA knowledge TO kb_app;
    ALTER DEFAULT PRIVILEGES IN SCHEMA knowledge GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO kb_app;
    ALTER DEFAULT PRIVILEGES IN SCHEMA knowledge GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO kb_app;
END $$;
