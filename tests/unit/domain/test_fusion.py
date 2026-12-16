import pytest

from kb.domain.fusion import reciprocal_rank_fusion


def test_items_found_by_both_channels_rank_first() -> None:
    fused = reciprocal_rank_fusion({"text": [1, 2, 3], "vector": [3, 4, 1]}, k=60)

    assert [r.item for r in fused][:2] == [1, 3]
    assert fused[0].channels == ("text", "vector")


def test_score_is_sum_of_reciprocal_ranks() -> None:
    fused = reciprocal_rank_fusion({"text": [7], "vector": [8, 7]}, k=10)

    assert fused[0].item == 7
    assert fused[0].score == pytest.approx(1 / 11 + 1 / 12)


def test_duplicates_within_one_channel_count_once() -> None:
    fused = reciprocal_rank_fusion({"text": [5, 5, 6]}, k=1)

    assert [(r.item, r.score) for r in fused] == [(5, 0.5), (6, pytest.approx(1 / 3))]


def test_empty_rankings_give_no_results() -> None:
    assert reciprocal_rank_fusion({"text": [], "vector": []}) == []


def test_non_positive_k_is_rejected() -> None:
    with pytest.raises(ValueError, match="positive"):
        reciprocal_rank_fusion({"text": [1]}, k=0)
