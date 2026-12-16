# Tenancy

One deployment can serve several tenants (customers, business units) whose documents and facts must never
mix. Isolation is enforced by PostgreSQL, not by remembering a filter in every query.

## How it works

- Every data table has `tenant_id` (migration 0009) with **row level security**: a transaction sees and
  writes only rows of its tenant, `app.tenant`, which `Database.transaction` sets from the current tenant
  (`kb.application.tenancy`). New rows get the tenant by default.
- The application works as role `kb_app` (`DATABASE_ROLE`, migration 0010): RLS does not apply to superusers
  or `BYPASSRLS` roles, and the user in `DATABASE_URL` often is one. Migrations and vector-index DDL run as
  the connecting user. Where the migrating user cannot create roles, an administrator runs
  `CREATE ROLE kb_app NOLOGIN NOBYPASSRLS; GRANT kb_app TO <migrating user>;` before `kb migrate`.
- With `MULTI_TENANT=true`, `kb serve`, `kb worker` and `kb mcp` refuse to start if their role bypasses RLS.
- Natural keys are per tenant: two tenants can both have a source `handbook`, an entity `Nordwind`.
- Entity ids are global, so the AGE graph is shared; relations only ever connect entities of one tenant
  (extraction and resolution run inside a tenant), and every query starts from entities and relations the
  tenant can see.

## Where the tenant comes from

| Process | Tenant |
|---|---|
| API | token claim `AUTH_TENANT_CLAIM` (default `tenant`) when `MULTI_TENANT=true` (a token without it: 401); otherwise `default` |
| worker | the job's tenant (a sync runs in its source's tenant; periodic jobs run per tenant) |
| `kb sync` | each source's `tenant` in `sources.yaml` |
| MCP server | `MCP_TENANT` (one process, one tenant) |
| `kb ontology migrate` / `diff`, `kb graph-rebuild` | all tenants (`*`): maintenance may change every tenant's rows but cannot create rows without a tenant |

Rate limits are per tenant and subject. Embedding spaces and the ontology are shared by all tenants.
