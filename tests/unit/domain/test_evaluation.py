import pytest

from kb.domain.evaluation import precision_recall, recall_at_k, reciprocal_rank


def test_recall_at_k_counts_expected_items_in_the_top_k() -> None:
    assert recall_at_k(["a", "b", "c"], ["a", "c"], k=2) == 0.5
    assert recall_at_k(["a", "b", "c"], ["a", "c"], k=3) == 1.0


def test_recall_at_k_is_perfect_when_nothing_is_expected() -> None:
    assert recall_at_k(["a"], [], k=1) == 1.0


def test_reciprocal_rank_uses_the_first_expected_hit() -> None:
    assert reciprocal_rank(["x", "y", "a"], ["a", "y"]) == 0.5
    assert reciprocal_rank(["x"], ["a"]) == 0.0


def test_precision_recall_of_extracted_facts() -> None:
    result = precision_recall({"a", "b", "x"}, {"a", "b", "c", "d"})

    assert result.precision == pytest.approx(2 / 3)
    assert result.recall == 0.5
    assert result.f1 == pytest.approx(2 * (2 / 3) * 0.5 / (2 / 3 + 0.5))


def test_precision_recall_handles_empty_sets() -> None:
    assert precision_recall(set[str](), set[str]()).f1 == 1.0
    assert precision_recall(set[str](), {"a"}).precision == 0.0
    assert precision_recall({"a"}, {"b"}).f1 == 0.0
