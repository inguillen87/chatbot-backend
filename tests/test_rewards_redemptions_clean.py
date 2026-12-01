import pytest

from routes.rewards_rules import _clean_redemptions


def test_benefits_are_normalized_with_safe_ids():
    items = _clean_redemptions([{"label": "Entrada al cine municipal", "points_cost": "150"},
                                {"label": "Entrada al cine municipal", "points_cost": 10, "description": "x"}])
    assert items[0]["id"] == "entrada_al_cine_municipal" and items[0]["points_cost"] == 150
    assert items[1]["id"] != items[0]["id"]


@pytest.mark.parametrize("bad", [[{"label": "x", "points_cost": 5}], [{"label": "Bien", "points_cost": 0}],
                                 [{"label": "Bien"}], [{}] * 11, "nope"])
def test_invalid_benefits_are_rejected(bad):
    with pytest.raises(ValueError):
        _clean_redemptions(bad)
