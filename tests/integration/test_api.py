"""HTTP contract: authentication and scopes, ACL, problem details, OpenAPI contract file up to date."""

import hashlib
import hmac
import json
from collections.abc import Iterator
from dataclasses import replace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr

from kb.api.app import create_app
from kb.api.auth import ADMIN, CURATE, READ, Authenticator
from kb.application.guard import ApiGuard, Limits
from kb.application.sources import parse_sources
from kb.bootstrap import Container
from kb.cli import main
from kb.domain.model import ExtractedEntity, ExtractedRelation, Extraction, Principal, Rejection
from tests.integration.conftest import ROOT

pytestmark = pytest.mark.integration

TOKENS = {
    "reader": Principal("reader", frozenset(), frozenset({READ})),
    "manager": Principal("manager", frozenset({"management"}), frozenset({READ})),
    "admin": Principal("admin", frozenset(), frozenset({READ, ADMIN})),
    "nobody": Principal("nobody"),
    "curator": Principal("curator", frozenset(), frozenset({READ, CURATE})),
    "limited": Principal("limited-reader", frozenset(), frozenset({READ})),
}


class TokenTable(Authenticator):
    """Opaque test tokens instead of JWTs (JWT validation itself is PyJWT's job)."""

    def __init__(self) -> None:
        pass

    def authenticate(self, token: str | None) -> Principal:
        if token not in TOKENS:
            raise HTTPException(401, "invalid token")
        return TOKENS[token]


@pytest.fixture(scope="module")
def client(kb: Container) -> Iterator[TestClient]:
    with TestClient(create_app(kb, TokenTable())) as test_client:
        yield test_client


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_requests_without_a_valid_token_are_rejected_as_problem_details(client: TestClient) -> None:
    response = client.post("/api/search", json={"query": "gwarancja"})

    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["status"] == 401


def test_endpoints_require_their_scope(client: TestClient) -> None:
    assert client.post("/api/search", json={"query": "x"}, headers=auth("nobody")).status_code == 403
    assert client.post("/api/sources/handbook/sync", headers=auth("reader")).status_code == 403


def test_search_returns_hits_the_caller_may_see(client: TestClient) -> None:
    body = {"query": "plan rozwoju 2027", "k": 5}

    reader = client.post("/api/search", json=body, headers=auth("reader")).json()
    manager = client.post("/api/search", json=body, headers=auth("manager")).json()

    assert "plan-2027.md" not in [h["document_uri"] for h in reader]
    assert manager[0]["document_uri"] == "plan-2027.md"


def test_invalid_input_is_a_bad_request(client: TestClient) -> None:
    assert client.post("/api/search", json={"query": ""}, headers=auth("reader")).status_code == 422
    response = client.post(
        "/api/graph/expand", json={"query": "Nordwind", "relations": ["urn:x#owns"]}, headers=auth("reader")
    )
    assert response.status_code == 400
    assert "unknown relation" in response.json()["detail"]


def test_graph_endpoints_return_facts_and_paths(client: TestClient) -> None:
    graph = client.post("/api/graph/expand", json={"query": "Anna Kowalska", "hops": 1}, headers=auth("reader")).json()
    names = {e["name"]: e["id"] for e in graph["entities"]}

    assert {"Anna Kowalska", "Nordwind Sp. z o.o."} <= set(names)
    paths = client.get(
        "/api/graph/paths",
        params={"from": names["Anna Kowalska"], "to": names["Nordwind Sp. z o.o."], "max_hops": 1},
        headers=auth("reader"),
    ).json()
    assert len(paths[0]["relations"]) == 1


def test_answer_cites_its_sources(client: TestClient) -> None:
    response = client.post("/api/answer", json={"question": "Ile trwa gwarancja?"}, headers=auth("reader")).json()

    assert response["grounded"]
    assert response["citations"][0]["document_uri"] == "gwarancja.md"


def test_admin_queues_a_source_sync(client: TestClient) -> None:
    assert client.post("/api/sources/handbook/sync", headers=auth("admin")).status_code == 202
    assert client.post("/api/sources/missing/sync", headers=auth("admin")).status_code == 404


def test_ontology_and_health_endpoints(client: TestClient) -> None:
    ontology = client.get("/api/ontology", headers=auth("reader")).json()

    assert {"Person", "Organization", "Product"} <= {c["name"] for c in ontology["classes"]}
    assert client.get("/healthz/live").json() == {"status": "ok"}
    assert client.get("/healthz/ready").status_code == 200


def test_committed_openapi_contract_is_up_to_date(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["openapi", "--check", str(ROOT / "docs" / "api" / "openapi.json")]) == 0
    assert json.loads((ROOT / "docs" / "api" / "openapi.json").read_text("utf-8"))["info"]["title"]
    capsys.readouterr()


def test_curator_reviews_rejected_facts_and_merge_candidates(client: TestClient, kb: Container) -> None:
    ns = kb.ontology.namespace
    chunk_id = kb.search.hybrid("gwarancja", Principal("t"), 1)[0].chunk_id
    fact = Extraction(
        (ExtractedEntity("Aura 12", f"{ns}Product"), ExtractedEntity("Nordwind", f"{ns}Organization")),
        (ExtractedRelation("Aura 12", f"{ns}manufactures", "Nordwind"),),
    )
    kb.store.save_rejections(chunk_id, "test", [Rejection("relation 'Aura 12' manufactures 'Nordwind'", "range", fact)])

    assert client.get("/api/curation/rejected-facts", headers=auth("reader")).status_code == 403
    listed = client.get("/api/curation/rejected-facts", headers=auth("curator")).json()
    item = next(i for i in listed if i["chunk_id"] == chunk_id and i["item"].startswith("relation 'Aura 12'"))
    assert item["relations"] == [["Aura 12", f"{ns}manufactures", "Nordwind"]]

    conflict = client.post(f"/api/curation/rejected-facts/{item['id']}/accept", headers=auth("curator"))
    assert conflict.status_code == 409
    assert "still rejects" in conflict.json()["detail"]
    assert client.post(f"/api/curation/rejected-facts/{item['id']}/dismiss", headers=auth("curator")).status_code == 204
    assert client.post(f"/api/curation/rejected-facts/{item['id']}/dismiss", headers=auth("curator")).status_code == 404
    assert client.get("/api/curation/merge-candidates", headers=auth("curator")).status_code == 200
    assert client.post("/api/curation/merge-candidates/999999/merge", headers=auth("curator")).status_code == 404
    assert client.post("/api/curation/merge-candidates/999999/reject", headers=auth("curator")).status_code == 404


def test_callers_are_rate_limited_per_group_and_audited(kb: Container) -> None:
    guard = ApiGuard(kb.store, kb.store, Limits(read_per_minute=2, answer_per_minute=1), store_queries=True)
    with TestClient(create_app(replace(kb, guard=guard), TokenTable())) as limited_client:
        statuses = [
            limited_client.post("/api/search", json={"query": "gwarancja"}, headers=auth("limited")).status_code
            for _ in range(3)
        ]
        answer = limited_client.post("/api/answer", json={"question": "Ile trwa gwarancja?"}, headers=auth("limited"))
        again = limited_client.post("/api/answer", json={"question": "Ile trwa gwarancja?"}, headers=auth("limited"))

    assert statuses == [200, 200, 429]
    assert answer.status_code == 200
    assert again.status_code == 429
    assert int(again.headers["Retry-After"]) >= 1
    assert again.json()["title"] == "Too many requests"
    events = kb.store.audit_events("limited-reader")
    assert [e[0] for e in events] == ["answer", "search", "search"]
    assert events[0][3] == "Ile trwa gwarancja?"
    assert kb.store.prune(36500) == 0


def test_signed_webhooks_queue_a_sync_of_their_source(kb: Container) -> None:
    sources = parse_sources({"sources": [{"id": "handbook", "connector": "filesystem", "webhook": True}]})
    settings = kb.settings.model_copy(update={"webhook_secret": SecretStr("hook-secret")})
    body = b'{"ref": "refs/heads/main"}'
    signature = "sha256=" + hmac.new(b"hook-secret", body, hashlib.sha256).hexdigest()

    with TestClient(create_app(replace(kb, sources=sources, settings=settings), TokenTable())) as hooks:
        accepted = hooks.post("/api/sources/handbook/webhook", content=body, headers={"X-Hub-Signature-256": signature})
        forged = hooks.post("/api/sources/handbook/webhook", content=body, headers={"X-Hub-Signature-256": "sha256=0"})
        gitlab = hooks.post("/api/sources/handbook/webhook", content=body, headers={"X-Gitlab-Token": "hook-secret"})
        unknown = hooks.post("/api/sources/internal/webhook", content=body, headers={"X-Gitlab-Token": "hook-secret"})

    assert (accepted.status_code, forged.status_code, gitlab.status_code, unknown.status_code) == (202, 401, 202, 404)
    assert accepted.json()["source_id"] == "handbook"
    assert kb.store.audit_events("webhook:handbook")[0][0] == "webhook"
