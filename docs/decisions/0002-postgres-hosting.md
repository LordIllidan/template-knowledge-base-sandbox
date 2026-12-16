# 0002: Where PostgreSQL with Apache AGE runs, and what to do where it cannot

Status: accepted (template default; availability checked December 2026, verify before choosing)

## Context

ADR 0001 keeps documents, vectors and the graph in one PostgreSQL 18 with pgvector and Apache AGE. AGE is a
compiled extension that must be loaded through `shared_preload_libraries`; a managed service can only run it
if the provider ships the binaries. pgvector is offered almost everywhere, AGE is not. The deployment target
therefore decides whether the template works as is, needs the database run by the team, or needs a
different graph backend.

Availability found in the providers' documentation (December 2026):

| Hosting | AGE | pgvector | Notes |
| --- | --- | --- | --- |
| Azure Database for PostgreSQL flexible server | yes: 1.8.1 on PG 18 (1.7.1 on 17, 1.6.0 on 14-16) [1] | yes (0.8.7 on PG 18) [1] | allow-list `age` (`azure.extensions`) and add it to `shared_preload_libraries` [1][2]; PG 17 support was reported as preview in early 2026 [3]: verify on the target version |
| Amazon RDS for PostgreSQL | not listed for any current version [4] | yes | no custom extensions; AWS takes extension requests by e-mail [5] |
| Amazon Aurora PostgreSQL | not listed for any current version [6] | yes | as above |
| Google Cloud SQL for PostgreSQL | not listed [7] | yes | "You cannot create your own extensions in Cloud SQL" [7] |
| Google AlloyDB | not listed [8] | yes (`vector`) [8] | |
| Self-hosted (VM or Kubernetes) | yes: `docker/postgres` (apache/age PG 18 + pgvector) | yes | the team runs backups, upgrades, HA |
| Kubernetes operator (CloudNativePG) | yes, with a custom operand image [9] or extension image volumes on PG 18 [10] | yes | `age` still has to be added to `shared_preload_libraries` in the `Cluster` spec [10] |

## Decision

- **Default production target: a managed PostgreSQL that ships AGE**, today Azure Database for PostgreSQL
  flexible server (PG 18). Enable `age` and `vector` in `azure.extensions`, add `age` to
  `shared_preload_libraries` (server restart), and run `kb migrate` (it runs `CREATE EXTENSION`; if the
  application role may not create extensions, an administrator runs the `CREATE EXTENSION` lines of
  `migrations/0001_knowledge_base.sql` once).
- **Otherwise: PostgreSQL run by the team** from the `docker/postgres` image. On Kubernetes use an operator
  for failover, backups and upgrades: CloudNativePG with an operand image built from the CloudNativePG
  PostgreSQL 18 image plus the AGE and pgvector packages (its image requirements: PostgreSQL binaries in
  `PATH`, no entrypoint needed, tag starting with the major version [9]), or with image volume extensions
  on PG 18 [10]; set `postgresql.shared_preload_libraries: [age]`. `deploy/overlays/dev` runs a single
  `docker/postgres` StatefulSet for development only (no replicas, no backups).
- **AWS RDS / Aurora, Cloud SQL, AlloyDB: not supported as is.** On these clouds either run PostgreSQL
  yourself (EKS/GKE with an operator, or a VM), or replace the graph projection (below).
- Whatever the host: `kb graph-rebuild` restores the graph from the tables, so the graph never needs its
  own backup (docs/references/operations.md).

## Consequences

- Moving between hosts is `pg_dump`/`pg_restore` plus `kb graph-rebuild`; tables are the only state.
- Without AGE the graph port (`GraphIndex` in `src/kb/application/ports.py`) needs another adapter. The
  projection holds only ids (`Entity {key}`, `Relation {key, type}`), so a recursive-CTE adapter over the
  `relation` table can implement neighbourhood and path queries on plain PostgreSQL (slower on deep or dense
  traversals), and `CREATE EXTENSION age` and the `create_graph` lines move out of migration 0001. Record
  that as a new ADR when a deployment needs it.
- SQL/PGQ (`GRAPH_TABLE`), once in a PostgreSQL release and on the managed services, would remove the
  extension requirement (ADR 0001).
- Provider extension lists change often: re-check the sources below (or `SHOW azure.extensions` /
  `SHOW rds.extensions` on the instance) before committing to a host.

## Sources

1. Microsoft Learn, "List of extensions and modules by name" (Azure Database for PostgreSQL flexible
   server), `age` and `vector` tables, updated 2026-07-13:
   https://learn.microsoft.com/en-us/azure/postgresql/extensions/concepts-extensions-versions
2. Microsoft Learn, "Extension considerations" (allow-listing and `shared_preload_libraries`):
   https://learn.microsoft.com/en-us/azure/postgresql/extensions/concepts-extensions-considerations
3. Microsoft Q&A, "Unable to enable Apache AGE extension on Azure PostgreSQL Flexible Server (PG 17.6)":
   https://learn.microsoft.com/en-za/answers/questions/5817689/unable-to-enable-apache-age-extension-on-azure-pos
4. AWS, "Extension versions for Amazon RDS for PostgreSQL":
   https://docs.aws.amazon.com/AmazonRDS/latest/PostgreSQLReleaseNotes/postgresql-extensions.html
5. AWS, "Supported PostgreSQL extension versions" (`rds.extensions`, extension requests):
   https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/PostgreSQL.Concepts.General.FeatureSupport.Extensions.html
6. AWS, "Extension versions for Amazon Aurora PostgreSQL":
   https://docs.aws.amazon.com/AmazonRDS/latest/AuroraPostgreSQLReleaseNotes/AuroraPostgreSQL.Extensions.html
7. Google Cloud, "Configure PostgreSQL extensions" (Cloud SQL):
   https://docs.cloud.google.com/sql/docs/postgres/extensions
8. Google Cloud, "Supported database extensions" (AlloyDB):
   https://docs.cloud.google.com/alloydb/docs/reference/extensions
9. CloudNativePG, "Container image requirements": https://cloudnative-pg.io/docs/1.28/container_images
10. CloudNativePG, "Image volume extensions": https://cloudnative-pg.io/docs/1.28/imagevolume_extensions
