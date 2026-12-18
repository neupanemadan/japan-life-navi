from app.search.hybrid import rrf


def test_rrf_rewards_items_found_by_both_searches() -> None:
    fused = rrf([[1, 2, 3], [3, 4]], k=60)
    ids = [i for i, _ in fused]
    assert ids[0] == 3  # 1/63 + 1/61 beats 1/61 alone
    assert dict(fused)[3] == 1 / 63 + 1 / 61
    assert set(ids) == {1, 2, 3, 4}


def test_rrf_of_nothing_is_empty() -> None:
    assert rrf([[], []]) == []
