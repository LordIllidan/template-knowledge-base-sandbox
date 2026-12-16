"""`kb` command line: serve, worker, migrate, sync, eval, ontology and source checks, MCP server."""

import argparse
import json
import logging
import sys
import time
from pathlib import Path

import yaml

from kb.application.evaluation import parse_suite, parse_thresholds
from kb.application.ontology_versions import OntologyStatus
from kb.application.tenancy import ALL_TENANTS, tenant_scope
from kb.bootstrap import Container, build, load_sources
from kb.domain.ontology_versions import fingerprint
from kb.infrastructure import telemetry
from kb.infrastructure.db import Database
from kb.infrastructure.migrations import migrate
from kb.infrastructure.ontology_rdf import knowledge_graph, load_ontology, shacl_report
from kb.infrastructure.settings import LoggingSettings, Settings
from kb.infrastructure.telemetry import JsonFormatter


def configure_logging(settings: LoggingSettings) -> None:
    handler = logging.StreamHandler(sys.stderr)
    if settings.log_format == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.basicConfig(level=settings.log_level.upper(), handlers=[handler])


def _check_isolation(container: Container) -> None:
    """Multi-tenant processes refuse to start when row level security would not apply to them."""
    if container.settings.multi_tenant and not container.database.isolates_tenants():
        raise SystemExit(
            "MULTI_TENANT=true but the database role bypasses row level security: set DATABASE_ROLE=kb_app "
            "(docs/references/tenancy.md)"
        )


def _telemetry(container: Container) -> None:
    """Traces and metrics of long-running processes (serve, worker, mcp) when an OTLP endpoint is set."""
    _check_isolation(container)
    settings = container.settings
    if telemetry.configure(settings.otel_service_name, settings.otel_exporter_otlp_endpoint):
        telemetry.register_metrics(container.usage, container.queue.stats)


def _settings() -> Settings:
    return Settings()  # values come from the environment


def cmd_migrate(_: argparse.Namespace) -> int:
    settings = _settings()
    database = Database(settings.database_url, max_size=1)
    database.open()
    try:
        applied = migrate(database, settings.migrations_dir)
    finally:
        database.close()
    print(f"applied: {', '.join(applied) if applied else 'nothing (up to date)'}")
    return 0


def cmd_serve(_: argparse.Namespace) -> int:
    import uvicorn

    from kb.api.app import create_app

    settings = _settings()
    container = build(settings)
    _telemetry(container)
    app = create_app(container)
    telemetry.instrument_app(app)
    try:
        uvicorn.run(app, host="0.0.0.0", port=settings.port, log_level=settings.log_level.lower())  # noqa: S104
    finally:
        container.close()
    return 0


def cmd_worker(args: argparse.Namespace) -> int:
    container = build(_settings())
    _telemetry(container)
    try:
        while True:
            container.worker.schedule_due_sources()
            processed = container.worker.run_once()
            if not processed:
                if args.once:
                    return 0
                container.worker.backfill()
                time.sleep(container.settings.worker_poll_seconds)
    finally:
        container.close()


def cmd_sync(args: argparse.Namespace) -> int:
    """Sync sources now and run the extraction jobs they queue (no worker needed)."""
    container = build(_settings())
    try:
        ids = args.source or [s.id for s in container.sources.sources if s.enabled]
        for source_id in ids:
            source = container.sources.source(source_id)
            with tenant_scope(source.tenant):
                print(container.ingestion.sync_source(source))
        container.worker.backfill()
        processed = 0
        while container.worker.run_once():
            processed += 1
        print(f"jobs processed: {processed}; queue: {container.queue.counts()}")
    finally:
        container.close()
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    container = build(_settings())
    try:
        suite = parse_suite(yaml.safe_load(Path(args.file).read_text(encoding="utf-8")))
        if args.thresholds:
            thresholds = parse_thresholds(yaml.safe_load(Path(args.thresholds).read_text(encoding="utf-8")))
            suite = suite.model_copy(update={"thresholds": thresholds})
        report = container.evaluation.run(suite, answers=args.answers)
    finally:
        container.close()
    if args.report:
        Path(args.report).write_text(json.dumps(report.to_json(), indent=2, ensure_ascii=False), encoding="utf-8")
    if args.summary:
        with Path(args.summary).open("a", encoding="utf-8") as summary:  # GITHUB_STEP_SUMMARY appends
            summary.write(report.to_markdown())
    print(json.dumps(report.metrics, indent=2))
    for miss in report.misses:
        print(f"miss: {miss}")
    for failure in report.failures:
        print(f"FAILED {failure}")
    return 0 if report.passed else 1


def cmd_entities(args: argparse.Namespace) -> int:
    """Entity resolution from the command line (the curator API comes with the `kb.curate` scope)."""
    container = build(_settings())
    try:
        with tenant_scope(args.tenant):
            return _entities(container, args)
    except (KeyError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    finally:
        container.close()


def _entities(container: Container, args: argparse.Namespace) -> int:
    by = f"cli:{args.by}"
    if args.action == "find":
        print(f"new candidates: {container.resolution.find_candidates()}")
    elif args.action == "list":
        for c in container.resolution.candidates(args.status, args.limit):
            pair = f"{c.entity.name} ({c.entity.id}) -> {c.target.name} ({c.target.id})"
            print(f"{c.id}	{c.score:.2f}	{c.reason}	{pair}")
    elif args.action == "merge":
        print(container.resolution.merge_candidate(args.id, by))
    else:
        container.resolution.reject(args.id, by)
        print(f"rejected {args.id}")
    return 0


def changelog_problems(directory: Path, ontology_fingerprint: str) -> list[str]:
    """A structural change of the ontology needs an entry in ontology/CHANGELOG.md naming its fingerprint:
    reviewers see the change, operators know to run `kb ontology migrate` after deploying it."""
    changelog = directory / "CHANGELOG.md"
    text = changelog.read_text(encoding="utf-8") if changelog.exists() else ""
    if ontology_fingerprint in text:
        return []
    problem = (
        f"structure changed (fingerprint {ontology_fingerprint}): add an entry to {changelog.as_posix()} with "
        "the fingerprint, what changed and the migration (renames: owl:deprecated + dcterms:isReplacedBy)"
    )
    return [problem]


def cmd_ontology(args: argparse.Namespace) -> int:
    directory = Path(args.dir)
    ontology = load_ontology(directory)
    if args.action == "fingerprint":
        print(fingerprint(ontology))
        return 0
    if args.action == "lint":
        problems = ontology.lint()
        problems += load_sources(Path(args.sources)).problems_with(ontology)
        problems += changelog_problems(directory, fingerprint(ontology))
        for problem in problems:
            print(f"ontology: {problem}")
        print(
            f"{len(ontology.classes)} classes, {len(ontology.relations)} relations, {len(ontology.concepts)} concepts"
        )
        return 1 if problems else 0
    container = build(_settings())
    try:
        # The ontology is shared: its migration covers the facts of every tenant.
        if args.action == "diff":
            with tenant_scope(ALL_TENANTS):
                return _print_status(container.ontology_versions.status())
        if args.action == "migrate":
            with tenant_scope(ALL_TENANTS):
                print(container.ontology_versions.migrate())
            return 0
        entities, relations = container.store.facts()
    finally:
        container.close()
    conforms, text = shacl_report(directory, knowledge_graph(entities, relations))
    print(text)
    return 0 if conforms else 1


def _print_status(status: OntologyStatus) -> int:
    stored = status.stored.fingerprint if status.stored else "none (run `kb ontology migrate` to record it)"
    print(f"ontology {status.current.fingerprint}, facts extracted with {stored}")
    changes = status.diff
    for title, items in [
        ("added classes", changes.added_classes),
        ("removed classes", changes.removed_classes),
        ("renamed classes", [f"{o} -> {n}" for o, n in changes.renamed_classes.items()]),
        ("added relations", changes.added_relations),
        ("removed relations", changes.removed_relations),
        ("renamed relations", [f"{o} -> {n}" for o, n in changes.renamed_relations.items()]),
    ]:
        for item in items:
            print(f"{title}: {item}")
    for iri, count in sorted(status.affected.items()):
        print(f"stored facts of {iri}: {count}")
    return 0 if status.up_to_date else 1


def cmd_communities(_: argparse.Namespace) -> int:
    container = build(_settings())
    try:
        for tenant in container.sources.tenants:
            with tenant_scope(tenant):
                print(f"{tenant}: {container.communities.refresh()}")
    finally:
        container.close()
    return 0


def cmd_graph_rebuild(_: argparse.Namespace) -> int:
    container = build(_settings())
    try:
        print(f"relations projected: {container.graph.rebuild()}")
    finally:
        container.close()
    return 0


def cmd_openapi(args: argparse.Namespace) -> int:
    """Print the OpenAPI contract, or compare it with the committed file (--check). Needs no database:
    routes use the container only when called."""
    from typing import cast

    from kb.api.app import create_app
    from kb.api.auth import Authenticator

    offline = Settings(database_url="postgresql://unused")
    app = create_app(cast(Container, None), Authenticator(offline))
    text = json.dumps(app.openapi(), indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    if args.check:
        if Path(args.check).read_text(encoding="utf-8") != text:
            print(f"{args.check} is out of date: run `just openapi` and review the API change", file=sys.stderr)
            return 1
        return 0
    sys.stdout.write(text)
    return 0


def cmd_mcp(_: argparse.Namespace) -> int:
    from kb.mcp_server.server import create_server

    container = build(_settings())
    _telemetry(container)
    try:
        create_server(container).run("stdio")
    finally:
        container.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kb", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="apply database migrations").set_defaults(run=cmd_migrate)
    commands.add_parser("serve", help="run the HTTP API").set_defaults(run=cmd_serve)
    worker = commands.add_parser("worker", help="run scheduled syncs and the job queue")
    worker.add_argument("--once", action="store_true", help="exit when the queue is empty")
    worker.set_defaults(run=cmd_worker)
    sync = commands.add_parser("sync", help="sync sources now (all enabled when none given)")
    sync.add_argument("source", nargs="*")
    sync.set_defaults(run=cmd_sync)
    evaluate = commands.add_parser("eval", help="retrieval/extraction quality against thresholds")
    evaluate.add_argument("--file", default="eval/retrieval.yaml")
    evaluate.add_argument("--thresholds", help="thresholds file replacing the suite's (eval/live.yaml)")
    evaluate.add_argument("--answers", action="store_true", help="also answer and judge (needs LLM_PROVIDER=claude)")
    evaluate.add_argument("--report", help="write the full report as JSON")
    evaluate.add_argument("--summary", help="append a Markdown summary (e.g. $GITHUB_STEP_SUMMARY)")
    evaluate.set_defaults(run=cmd_eval)
    entities = commands.add_parser("entities", help="entity resolution: find, list, merge or reject candidates")
    entities.add_argument("action", choices=["find", "list", "merge", "reject"])
    entities.add_argument("id", nargs="?", type=int, help="candidate id (merge, reject)")
    entities.add_argument("--status", default="open", choices=["open", "rejected"])
    entities.add_argument("--limit", type=int, default=50)
    entities.add_argument("--by", default="operator", help="who decides (written to the merge log)")
    entities.add_argument("--tenant", default="default")
    entities.set_defaults(run=cmd_entities)
    onto = commands.add_parser(
        "ontology",
        help="lint, fingerprint, validate stored facts (SHACL), diff against or migrate the stored facts",
    )
    onto.add_argument("action", choices=["lint", "fingerprint", "validate", "diff", "migrate"])
    onto.add_argument("--dir", default="ontology")
    onto.add_argument("--sources", default="sources.yaml")
    onto.set_defaults(run=cmd_ontology)
    commands.add_parser("communities", help="detect and summarize graph communities now").set_defaults(
        run=cmd_communities
    )
    commands.add_parser("graph-rebuild", help="recreate the AGE projection from the tables").set_defaults(
        run=cmd_graph_rebuild
    )
    openapi = commands.add_parser("openapi", help="print the OpenAPI contract")
    openapi.add_argument("--check", metavar="FILE", help="fail if FILE differs from the generated contract")
    openapi.set_defaults(run=cmd_openapi)
    commands.add_parser("mcp", help="run the MCP server on stdio").set_defaults(run=cmd_mcp)

    args = parser.parse_args(argv)
    configure_logging(LoggingSettings())
    result: int = args.run(args)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
