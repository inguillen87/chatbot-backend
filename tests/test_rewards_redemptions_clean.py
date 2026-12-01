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


def test_superadmin_and_delegated_admin_can_manage_benefits(monkeypatch):
    from types import SimpleNamespace
    import utils.roles as roles
    import utils.tenant_admin_access as access
    from routes import rewards_rules
    tenant = SimpleNamespace(municipio_id=1, pyme_id=None)
    owner = SimpleNamespace(id=1, rol='usuario')
    outsider = SimpleNamespace(id=9, rol='usuario')
    monkeypatch.setattr(roles, 'is_authorized_superadmin_user', lambda u: u.rol == 'superadmin')
    monkeypatch.setattr(access, 'can_manage_tenant_control_plane', lambda u, t, **k: u.id == 5)
    assert rewards_rules._is_tenant_admin(owner, tenant)
    assert rewards_rules._is_tenant_admin(SimpleNamespace(id=7, rol='superadmin'), tenant)
    assert rewards_rules._is_tenant_admin(SimpleNamespace(id=5, rol='usuario'), tenant)
    assert not rewards_rules._is_tenant_admin(outsider, tenant)
