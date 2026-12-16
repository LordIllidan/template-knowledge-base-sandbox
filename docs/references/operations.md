# Operations runbook

How kb-example is deployed, migrated, scaled, backed up and restored. Where the database can run:
[ADR 0002](../decisions/0002-postgres-hosting.md). State lives only in PostgreSQL; the tables are the truth
and the Apache AGE graph is a projection rebuilt from them ([ADR 0001](../decisions/0001-tables-with-age-projection.md)).

## Workloads

One image (`Dockerfile`, user 10001, port 8000) runs every process:

| Process | Command | Kubernetes (`deploy/base`) |
| --- | --- | --- |
| API | `kb serve` | Deployment `kb-example-api` + Service (port 80), probes `/healthz/live` (startup, liveness) and `/healthz/ready` (readiness: 503 while the database does not answer), PodDisruptionBudget |
| Migrations | `kb migrate` | init container of the API pods |
| Worker | `kb worker` | Deployment `kb-example-worker` (scheduled syncs, extraction jobs, backfills, entity resolution) |
| MCP server | `kb mcp` | none: stdio, started by the agent that uses it (`just mcp`) |

Pods run as non-root with a read-only root filesystem, no capabilities and the `RuntimeDefault` seccomp
profile; `/tmp` is an `emptyDir` (Git sources clone there).

## Deploy

Manifests are kustomize: `deploy/base` plus an overlay per environment.

- `deploy/overlays/dev`: local cluster (kind, k3d, Docker Desktop) with its own single-replica PostgreSQL
  StatefulSet (`docker/postgres` image, PersistentVolumeClaim), offline embeddings, dev authentication.

  ```sh
  docker build -t kb-example:local .
  docker build -t kb-example-postgres:local docker/postgres
  kind load docker-image kb-example:local kb-example-postgres:local   # kind only
  kubectl apply -k deploy/overlays/dev
  kubectl port-forward svc/kb-example-api 8080:80
  ```

- `deploy/overlays/prod`: external PostgreSQL (ADR 0002), two or more API replicas, HorizontalPodAutoscaler
  (CPU, needs metrics-server). Before the first deploy: create the Secret (below), set `AUTH_ISSUER` and
  `AUTH_AUDIENCE` in the overlay, and pin the image by digest:

  ```sh
  cd deploy/overlays/prod
  kustomize edit set image app=ghcr.io/my-org/kb-example@sha256:<digest>
  kubectl apply -k .            # or let Argo CD / Flux apply the overlay
  kubectl rollout status deploy/kb-example-api deploy/kb-example-worker
  ```

`just deploy-check` (and the `manifests` job of `security.yml`) builds every overlay and validates it with
kubeconform against the Kubernetes schemas. Run it after changing `deploy/`.

Sources: the image contains `sources.yaml`, `ontology/` and `migrations/`. Filesystem sources need their
files in the pod (a volume mounted under the working directory `/app`, matching `path`); in a cluster prefer
Git or web sources. To change `sources.yaml` without a new image, mount a ConfigMap over
`/app/sources.yaml` (or set `SOURCES_FILE`).

## Secrets

Every environment provides one Secret named `kb-example-secrets` (the dev overlay generates a local
one). Create it from a secret store (External Secrets Operator, Sealed Secrets, a CSI driver) or by hand;
never commit values.

| Key | Required | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | yes | `postgresql://user:password@host:5432/kb_example?sslmode=require` |
| `EMBEDDING_API_KEY` | with `EMBEDDING_PROVIDER=openai` | key of the embeddings endpoint |
| `ANTHROPIC_API_KEY` | with `LLM_PROVIDER=claude` or `RERANK_PROVIDER=claude` | extraction, chunk contexts, answers, judge |
| `GIT_TOKEN` | private Git sources | read-only token (`GIT_USERNAME` in the ConfigMap if not `x-access-token`) |
| `RERANK_API_KEY` | with `RERANK_PROVIDER=http` | Cohere / Voyage AI / Jina / TEI key |

```sh
kubectl create secret generic kb-example-secrets \
  --from-literal=DATABASE_URL='postgresql://...' \
  --from-literal=EMBEDDING_API_KEY='...' \
  --from-literal=ANTHROPIC_API_KEY='...'
```

Non-secret settings are in the `settings` ConfigMap (`configMapGenerator` in `deploy/base`, merged by each
overlay; all variables: `src/kb/infrastructure/settings.py`). A change produces a new ConfigMap name, so the
pods roll.

## Migrations

`kb migrate` applies `migrations/NNNN_*.sql` forward-only, each in its own transaction, under an advisory
lock: several API pods starting at once apply each migration exactly once. It runs as the init container of
every API pod, so a deploy migrates before the new code serves traffic.

- Migrations must be compatible with the previous release still running (expand, deploy, contract): add
  columns and tables first, drop them in a later release.
- Migration 0001 runs `CREATE EXTENSION vector` and `age`. If the application role may not create
  extensions (common on managed services), an administrator runs those statements once before the first
  deploy.
- A failed migration keeps the new API pods in `Init`; the old ones keep serving. Fix forward with a new
  migration; never edit an applied one.

## Scaling

- **Workers**: scale freely (`kubectl scale deploy/kb-example-worker --replicas=3`). Jobs are claimed
  with `FOR UPDATE SKIP LOCKED`, so two workers never take the same job; deduplication keys stop duplicate
  syncs. Language model rate limits are the usual ceiling.
- **API**: stateless; the prod overlay's HPA keeps 2 to 6 replicas at 70 % CPU.
- **Connections**: every process holds a pool of up to 10 connections. Keep
  `(API max replicas + workers) x 10` below the server's `max_connections`, or put PgBouncer (transaction
  mode) in front.
- **Database**: vector (HNSW) and full-text indexes live in memory best; size RAM to the indexes, not only
  to the data.

## Backup

Back up the whole database, excluding nothing:

```sh
pg_dump --format=custom --file="kb_example-$(date -u +%Y%m%dT%H%M%SZ).dump" "$DATABASE_URL"
```

- `--format=custom` (`-Fc`) is compressed and lets `pg_restore` restore selectively and in parallel.
- The dump includes the `ag_catalog` graph metadata and the `knowledge` graph schema. They are only a
  projection: if they are damaged or the AGE version changes, `kb graph-rebuild` recreates them from the
  tables, so the graph never needs a backup of its own.
- Managed services: keep their point-in-time recovery (PITR) on as well; the logical dump is the portable
  copy (another region, another provider, a restore test).
- Store dumps encrypted, outside the database's account or subscription, with a retention policy.

## Restore

Into a new, empty database (never over the live one):

```sh
createdb "kb_example_restored"                     # the server needs pgvector, AGE, shared_preload_libraries=age
pg_restore --no-owner --exit-on-error --dbname="$RESTORED_URL" kb_example-<timestamp>.dump
DATABASE_URL="$RESTORED_URL" kb migrate              # schema up to the deployed release
DATABASE_URL="$RESTORED_URL" kb graph-rebuild        # graph projection from the tables
DATABASE_URL="$RESTORED_URL" kb eval                 # retrieval/extraction thresholds still pass
```

- Restore with a role that may create the `vector` and `age` extensions (the dump contains
  `CREATE EXTENSION`); `--no-owner` makes that role own the restored objects.
- `kb graph-rebuild` is required, not optional: `pg_restore` recreates the graph schema under a new object
  id while the AGE catalog keeps the old one ("graph with oid ... does not exist"); the rebuild repairs the
  catalog and re-projects every entity and relation.
- `kb eval` runs `eval/retrieval.yaml` against the restored data. With production data use a suite written
  for it; the sample suite only proves the sample corpus.
- Then point `DATABASE_URL` in the Secret at the restored database and roll the pods
  (`kubectl rollout restart deploy/kb-example-api deploy/kb-example-worker`).

`tests/integration/test_backup_restore.py` runs exactly this sequence (dump, restore into a new database,
migrate, graph rebuild, eval, search) in CI.

## RPO and RTO

- **RPO** (data that can be lost): with nightly dumps alone, up to 24 hours; with the provider's PITR,
  minutes. Documents and chunks are re-derivable from the sources (`kb sync`), but curation is not: entity
  merges and rejections, extraction results (paid language model calls) and job history exist only in
  the database. Choose PITR when curation matters.
- **RTO** (time to serve again): restore time (roughly proportional to the dump size plus index builds,
  HNSW being the slowest) + `kb graph-rebuild` (proportional to relations) + a rollout. Measure it with a
  restore drill on a production-sized dump and write the number here; repeat the drill at least quarterly.
- Embeddings are in the dump; a restore does not re-embed. A changed `EMBEDDING_SPACE` would (backfill).
