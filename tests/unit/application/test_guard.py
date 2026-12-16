import pytest

from kb.application.guard import ApiGuard, Limits, RateLimited
from tests.unit.fakes import FakeAudit, FakeLimiter


def test_each_group_has_its_own_limit_per_caller() -> None:
    guard = ApiGuard(FakeLimiter(), FakeAudit(), Limits(read_per_minute=2, answer_per_minute=1, write_per_minute=1))

    guard.admit("anna", "read")
    guard.admit("anna", "read")
    guard.admit("anna", "answer")
    guard.admit("jan", "read")

    with pytest.raises(RateLimited) as limited:
        guard.admit("anna", "read")
    assert limited.value.retry_after == 30.0
    with pytest.raises(RateLimited):
        guard.admit("anna", "answer")


def test_zero_means_unlimited() -> None:
    guard = ApiGuard(FakeLimiter(), FakeAudit(), Limits(read_per_minute=0))

    for _ in range(500):
        guard.admit("anna", "read")

    assert Limits().per_minute("curate") == Limits().write_per_minute


def test_audit_keeps_a_query_hash_and_the_text_only_when_enabled() -> None:
    private, verbose = FakeAudit(), FakeAudit()

    ApiGuard(FakeLimiter(), private, Limits()).audit("anna", "search", query="pensja Jana")
    ApiGuard(FakeLimiter(), verbose, Limits(), store_queries=True).audit("anna", "search", query="pensja Jana")
    ApiGuard(FakeLimiter(), private, Limits()).audit("anna", "sync", "docs")

    (subject, action, _, digest, text), sync = private.events
    assert (subject, action, text) == ("anna", "search", None)
    assert digest is not None
    assert len(digest) == 16
    assert verbose.events[0][4] == "pensja Jana"
    assert sync[3] is None
