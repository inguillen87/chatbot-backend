"""Communities structure: additive schema operation, tenant scoping and unit rules."""
from decimal import Decimal

import pytest
from sqlalchemy import inspect

from models import AuditEvent, TenantProfile, db
from models_comunidades import TABLES, Comunidad, ComunidadUnidad
from routes.comunidades_admin import comunidades_admin_bp
from services import comunidades as service
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)

ADMIN = "/api/internal/comunidades/esquema"


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_admin_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    return http


def _tenants():
    return [row.id for row in TenantProfile.query.order_by(TenantProfile.id).limit(2)]


def test_schema_operation_creates_only_missing_module_tables_and_is_audited(panel):
    for table in reversed(TABLES):
        table.drop(bind=db.engine, checkfirst=True)
    others = set(inspect(db.engine).get_table_names())
    assert panel.client.post(ADMIN).status_code == 401
    assert set(inspect(db.engine).get_table_names()) == others
    before = panel.client.get(ADMIN, headers=panel.auth).get_json()
    assert before["ready"] is False and not any(before["tables"].values())
    done = panel.client.post(ADMIN, headers=panel.auth).get_json()
    assert done["ready"] and sorted(done["created"]) == sorted(t.name for t in TABLES)
    assert set(inspect(db.engine).get_table_names()) == others | {t.name for t in TABLES}
    again = panel.client.post(ADMIN, headers=panel.auth).get_json()
    assert again["ready"] and again["created"] == []
    assert AuditEvent.query.filter_by(event_type="comunidades_esquema_created").count() == 1


def test_communities_and_units_are_scoped_and_coefficients_cannot_exceed_100(panel):
    service.ensure_schema(db.engine)
    first, second = _tenants()
    torre = service.crear_comunidad(db.session, first, {"nombre": "  Torre   Sol ", "direccion": "Calle 1"})
    db.session.commit()
    assert torre.nombre == "Torre Sol" and torre.moneda == "ARS" and torre.pais == "AR"
    with pytest.raises(service.ComunidadError, match="comunidad_nombre_repetido"):
        service.crear_comunidad(db.session, first, {"nombre": "torre sol"})
    for bad in ({"nombre": ""}, {"nombre": "X", "tipo": "hotel"}, {"nombre": "X", "moneda": "pesos"},
                {"nombre": "X", "tenant_id": second}):
        with pytest.raises(service.ComunidadError, match="comunidad_campo_invalido"):
            service.crear_comunidad(db.session, first, bad)
    # The same name is free for another organization, and each sees only its own.
    service.crear_comunidad(db.session, second, {"nombre": "Torre Sol", "tipo": "barrio_cerrado"})
    db.session.commit()
    assert [c["nombre"] for c in service.resumen(db.session, first)] == ["Torre Sol"]
    with pytest.raises(service.ComunidadError, match="comunidad_no_encontrada"):
        service.detalle(db.session, second, torre.id)
    with pytest.raises(service.ComunidadError, match="comunidad_no_encontrada"):
        service.cargar_unidades(db.session, second, torre.id, [{"codigo": "1A"}])

    result = service.cargar_unidades(db.session, first, torre.id, [
        {"codigo": "1º A", "piso": "1", "coeficiente": "33,333333"},
        {"codigo": "1º B", "piso": "1", "coeficiente": 33.333333},
        {"codigo": "Cochera 1", "tipo": "cochera"}])
    db.session.commit()
    assert result == {"creadas": 3, "actualizadas": 0, "coeficiente_total": "66.666666"}
    update = service.cargar_unidades(db.session, first, torre.id, [{"codigo": "cochera 1", "coeficiente": "33.333334"}])
    db.session.commit()
    assert update["creadas"] == 0 and update["actualizadas"] == 1 and Decimal(update["coeficiente_total"]) == 100
    with pytest.raises(service.ComunidadError, match="unidades_coeficiente_supera_100"):
        service.cargar_unidades(db.session, first, torre.id, [{"codigo": "2º A", "coeficiente": "0.000001"}])
    db.session.rollback()
    for bad, code in (([{"codigo": "A"}, {"codigo": "a"}], "unidad_codigo_repetido"),
                      ([{"codigo": "<script>"}], "unidad_codigo_invalido"),
                      ([{"codigo": "9", "coeficiente": "-1"}], "unidad_coeficiente_invalido"),
                      ([{"codigo": "9", "coeficiente": "1.0000001"}], "unidad_coeficiente_invalido"),
                      ([], "unidades_lista_invalida")):
        with pytest.raises(service.ComunidadError, match=code):
            service.cargar_unidades(db.session, first, torre.id, bad)
        db.session.rollback()
    detail = service.detalle(db.session, first, torre.id)
    assert [u["codigo"] for u in detail["unidades"]] == ["1º A", "1º B", "Cochera 1"]
    assert ComunidadUnidad.query.filter_by(tenant_id=first).count() == 3
    assert Comunidad.query.count() == 2
    assert service.resumen(db.session, first)[0]["unidades"] == 3


def test_panel_api_requires_a_signed_in_panel_user(panel):
    from routes.comunidades_routes import comunidades_bp
    panel.app.register_blueprint(comunidades_bp)
    assert panel.client.get("/api/v1/comunidades").status_code in (401, 403)
    assert panel.client.post("/api/v1/comunidades", json={"nombre": "X"}).status_code in (401, 403)
    assert panel.client.post("/api/v1/comunidades/1/unidades", json={"unidades": [{"codigo": "1"}]}).status_code in (401, 403)
    assert Comunidad.query.count() == 0


def test_super_admin_works_on_one_named_organization_and_never_without_naming_it(panel):
    from routes.comunidades_routes import comunidades_bp
    panel.app.register_blueprint(comunidades_bp)
    service.ensure_schema(db.engine)
    tenant = TenantProfile.query.order_by(TenantProfile.id).first()
    other = TenantProfile.query.order_by(TenantProfile.id.desc()).first()
    assert tenant.slug and other.slug and tenant.id != other.id
    assert panel.client.get("/api/v1/comunidades", headers=panel.auth).status_code == 403
    assert panel.client.get("/api/v1/comunidades?tenant_slug=no-existe", headers=panel.auth).status_code == 403
    assert panel.client.get("/api/v1/comunidades?tenant_slug=../x", headers=panel.auth).status_code == 403
    made = panel.client.post("/api/v1/comunidades?tenant_slug=" + tenant.slug, headers=panel.auth,
                             json={"nombre": "Edificio Demo"})
    assert made.status_code == 201, made.get_json()
    community = made.get_json()["comunidad"]["id"]
    loaded = panel.client.post(f"/api/v1/comunidades/{community}/unidades?tenant_slug=" + tenant.slug,
                               headers=panel.auth, json={"unidades": [{"codigo": "1A", "coeficiente": "50"}]})
    assert loaded.status_code == 201 and loaded.get_json()["creadas"] == 1
    mine = panel.client.get("/api/v1/comunidades?tenant_slug=" + tenant.slug, headers=panel.auth).get_json()
    assert [c["nombre"] for c in mine["comunidades"]] == ["Edificio Demo"] and mine["comunidades"][0]["unidades"] == 1
    theirs = panel.client.get("/api/v1/comunidades?tenant_slug=" + other.slug, headers=panel.auth).get_json()
    assert theirs["comunidades"] == []
    assert panel.client.get(f"/api/v1/comunidades/{community}?tenant_slug=" + other.slug, headers=panel.auth).status_code == 404


def test_an_organization_of_the_line_is_presented_as_its_own_type(panel):
    from routes.comunidades_routes import comunidades_bp
    from services.comunidades_rubro import ensure_comunidades_rubros, is_comunidades, requested_line
    from services.organization_type_presentation import organization_type_descriptor
    panel.app.register_blueprint(comunidades_bp)
    service.ensure_schema(db.engine)
    ensure_comunidades_rubros(db.session)
    db.session.commit()
    assert all(requested_line(name) for name in ("comunidad", "Comunidades", " consorcios "))
    assert not any(requested_line(name) for name in ("municipio", "pyme", "colegio", "", None, 3))
    assert organization_type_descriptor("municipio")["organization_type_label"] == "Gobierno"
    assert organization_type_descriptor("municipio", "comunidades")["organization_type_label"] == "Comunidades"
    tenant = TenantProfile.query.order_by(TenantProfile.id).first()
    kind, slug = tenant.tipo, tenant.slug
    listed = panel.client.get("/api/v1/comunidades?tenant_slug=" + slug, headers=panel.auth).get_json()
    assert listed["organizacion"] == {"nombre": tenant.nombre, "slug": slug, "linea_comunidades": False}
    assert panel.client.post("/api/v1/comunidades/organizacion/linea").status_code in (401, 403)
    assert panel.client.post("/api/v1/comunidades/organizacion/linea", headers=panel.auth).status_code == 403
    marked = panel.client.post("/api/v1/comunidades/organizacion/linea?tenant_slug=" + slug, headers=panel.auth)
    assert marked.status_code == 201 and marked.get_json()["organizacion"]["linea_comunidades"] is True
    db.session.expire_all()
    tenant = db.session.get(TenantProfile, tenant.id)
    # The line is a label on top: the engine the organization already runs on is untouched.
    assert is_comunidades(tenant) and tenant.tipo == kind and tenant.configuracion["tenant_line"] == "comunidades"
