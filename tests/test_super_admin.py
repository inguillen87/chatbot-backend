from models import User, TenantProfile
from app import db
from tests.auth_test_utils import clerk_superadmin_headers

def test_super_admin_flow(client):
    # 1. Create Super Admin
    sa = User(name="Super Admin", email="sa@chatboc.ar", rol="super_admin")
    sa.set_password("admin123")
    db.session.add(sa)
    db.session.commit()

    # Superadmin access is issued exclusively by the verified Clerk exchange.
    headers = clerk_superadmin_headers(sa)

    # 2. Create Tenant
    payload = {
        "slug": "new-tenant",
        "nombre": "New Tenant",
        "tipo": "pyme",
        "email_admin": "admin@newtenant.com"
    }
    resp = client.post("/api/admin/tenants", json=payload, headers=headers)
    assert resp.status_code == 201
    assert resp.json['slug'] == "new-tenant"

    # 3. List Tenants
    resp = client.get("/api/admin/tenants", headers=headers)
    assert resp.status_code == 200
    assert len(resp.json['tenants']) >= 1

    # 4. Impersonate
    resp = client.post("/api/admin/tenants/new-tenant/impersonate", headers=headers)
    assert resp.status_code == 200
    assert "token" in resp.json


def test_super_admin_creates_an_organization_of_the_communities_line(client):
    """«comunidad» is its own type for people; inside it keeps the claims engine (tipo municipio)."""
    sa = User(name="Super Admin", email="sa-comunidades@chatboc.ar", rol="super_admin")
    sa.set_password("admin123")
    db.session.add(sa)
    db.session.commit()
    headers = clerk_superadmin_headers(sa)
    resp = client.post("/api/admin/tenants", headers=headers,
                       json={"slug": "admin-consorcios", "nombre": "Administración de Consorcios", "tipo": "comunidad"})
    assert resp.status_code == 201, resp.json
    tenant = TenantProfile.query.filter_by(slug="admin-consorcios").one()
    assert tenant.tipo == "municipio" and tenant.vertical == "comunidades"
    assert tenant.configuracion["tenant_line"] == "comunidades"
    listed = client.get("/api/admin/tenants", headers=headers).json["tenants"]
    row = next(item for item in listed if item["slug"] == "admin-consorcios")
    assert row.get("organization_type_label") == "Comunidades"
    # Other types are created exactly as before.
    plain = client.post("/api/admin/tenants", headers=headers,
                        json={"slug": "plain-gov", "nombre": "Plain Gov", "tipo": "municipio"})
    assert plain.status_code == 201
    assert TenantProfile.query.filter_by(slug="plain-gov").one().vertical != "comunidades"
