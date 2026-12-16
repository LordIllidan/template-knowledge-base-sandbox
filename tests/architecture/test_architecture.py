"""Architecture of the production code (docs/references/architecture.md): layers, where SDKs and drivers may
be used, and how SQL and Cypher are built. Failing here means the design changed: fix the code, or change
the rule with a human (and the document)."""

import ast
import sys

import yaml

from tests.architecture.support import ROOT, SRC, Module, modules, top, under

STDLIB = set(sys.stdlib_module_names)
ALL = modules(SRC)


def by_package(package: str) -> list[Module]:
    return [m for m in ALL if under(m.name, package)]


def violations(package: str, allowed: set[str], allowed_kb: tuple[str, ...]) -> list[str]:
    problems = []
    for module in by_package(package):
        for line, name in module.imports():
            if under(name, "kb"):
                if not under(name, *allowed_kb):
                    problems.append(f"{module.rel}:{line} imports {name}")
            elif top(name) not in STDLIB and top(name) not in allowed:
                problems.append(f"{module.rel}:{line} imports {name}")
    return problems


def test_domain_depends_only_on_the_standard_library() -> None:
    assert violations("kb.domain", set(), ("kb.domain",)) == []


def test_application_depends_only_on_domain_and_pydantic() -> None:
    assert violations("kb.application", {"pydantic"}, ("kb.domain", "kb.application")) == []


def test_infrastructure_does_not_depend_on_delivery() -> None:
    allowed = {
        "psycopg",
        "psycopg_pool",
        "pydantic",
        "pydantic_settings",
        "httpx",
        "anthropic",
        "rdflib",
        "pyshacl",
        "pypdf",
        "docx",
        "pptx",
        "openpyxl",
        "dulwich",
        "networkx",
        "opentelemetry",
        "boto3",
        "mypy_boto3_s3",
    }
    assert violations("kb.infrastructure", allowed, ("kb.domain", "kb.application", "kb.infrastructure")) == []


def test_api_uses_use_cases_not_adapters() -> None:
    allowed = {"fastapi", "pydantic", "jwt"}
    kb = ("kb.domain", "kb.application", "kb.api", "kb.bootstrap", "kb.infrastructure.settings")
    assert violations("kb.api", allowed, kb) == []
    assert violations("kb.mcp_server", {"mcp"}, ("kb.domain", "kb.bootstrap", "kb.application.tenancy")) == []


def test_each_external_system_has_one_adapter() -> None:
    owners = {
        "anthropic": {"kb.infrastructure.llm", "kb.infrastructure.rerankers"},
        "rdflib": {"kb.infrastructure.ontology_rdf"},
        "pyshacl": {"kb.infrastructure.ontology_rdf"},
        "pypdf": {"kb.infrastructure.parsers"},
        "docx": {"kb.infrastructure.parsers"},
        "pptx": {"kb.infrastructure.parsers"},
        "openpyxl": {"kb.infrastructure.parsers"},
        "dulwich": {"kb.infrastructure.connectors"},
        "networkx": {"kb.infrastructure.communities"},
        "opentelemetry": {"kb.infrastructure.telemetry"},
        "httpx": {
            "kb.infrastructure.connectors",
            "kb.infrastructure.cloud_connectors",
            "kb.infrastructure.embedders",
            "kb.infrastructure.rerankers",
            "kb.infrastructure.parsers",
        },
        "boto3": {"kb.infrastructure.cloud_connectors"},
        "psycopg": {
            "kb.infrastructure.db",
            "kb.infrastructure.postgres",
            "kb.infrastructure.graph",
            "kb.infrastructure.queue",
            "kb.infrastructure.migrations",
        },
    }
    problems = [
        f"{m.rel}:{line} uses {name}"
        for m in ALL
        for line, name in m.imports()
        if top(name) in owners and m.name not in owners[top(name)]
    ]
    assert problems == [], "one adapter per external system keeps the rest testable with fakes"


def test_cypher_lives_only_in_the_graph_adapter() -> None:
    problems = [
        m.rel for m in ALL if m.name != "kb.infrastructure.graph" and "cypher(" in m.path.read_text(encoding="utf-8")
    ]
    assert problems == []


def test_sql_is_never_built_with_f_strings() -> None:
    """Values go as parameters; dynamic identifiers through psycopg.sql (Identifier, Literal)."""
    problems = []
    for module in ALL:
        for node in ast.walk(module.tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            if name in {"execute", "executemany", "SQL"} and isinstance(node.args[0], ast.JoinedStr | ast.BinOp):
                problems.append(f"{module.rel}:{node.lineno}")
    assert problems == []


def test_environment_is_read_only_through_settings() -> None:
    allowed = {"kb.infrastructure.settings", "kb.mcp_server.server"}
    problems = [
        f"{m.rel}:{node.lineno}"
        for m in ALL
        if m.name not in allowed
        for node in ast.walk(m.tree)
        if isinstance(node, ast.Attribute) and node.attr in {"environ", "getenv"}
    ]
    assert problems == []


def test_project_sast_rules_parse() -> None:
    """The Opengrep rules (security.yml) are YAML a scanner accepts: a broken file fails the scan of every PR."""
    problems = []
    for file in sorted((ROOT / ".opengrep").glob("*.yml")):
        rules = yaml.safe_load(file.read_text(encoding="utf-8")).get("rules", [])
        problems += [
            f"{file.name}: rule without id/message/languages"
            for r in rules
            if not {"id", "message", "languages"} <= set(r)
        ]
    assert problems == []
