"""Presupuestos comparados: quotes per work, the same comparison in panel and portal, vote or choose."""
import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_portal as portal
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_presupuestos_comparados(panel):
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    c = service.crear_comunidad(db.session, t.id, {"nombre": "Torre Presupuestos"}).id
    service.cargar_unidades(db.session, t.id, c, [{"codigo": "U1", "coeficiente": "100"}])
    service.cargar_personas(db.session, t.id, c, [{"nombre": "Ana Ejemplo", "unidad": "U1", "telefono": "5491155554401"}])
    db.session.commit()
    q = f"?tenant_slug={t.slug}"
    base = f"/api/v1/comunidades/{c}/obras"
    post = lambda path, body=None: panel.client.post(f"{base}{path}{q}", json=body or {}, headers=panel.auth)

    obra = post("", {"titulo": "Impermeabilizar la terraza"}).get_json()["obra"]["id"]
    assert post(f"/{obra}/presupuestos/votar").status_code == 409  # faltan
    r = post(f"/{obra}/presupuestos", {"proveedor": "Techos del Sur", "importe": "1200000", "plazo_dias": 20, "garantia_meses": 24})
    assert r.status_code == 201 and r.get_json()["obra"]["presupuestos"][0]["mas_barato"] is False  # solo uno: sin medallas
    assert post(f"/{obra}/presupuestos", {"proveedor": "techos del sur", "importe": "1"}).status_code == 409
    assert post(f"/{obra}/presupuestos", {"proveedor": "X", "importe": "-5"}).status_code == 400
    post(f"/{obra}/presupuestos", {"proveedor": "Membranas Rápidas", "importe": "1500000,50", "plazo_dias": 10, "garantia_meses": 12})
    r = post(f"/{obra}/presupuestos", {"proveedor": "Cubiertas Norte", "importe": 1320000, "garantia_meses": 60, "detalle": "Incluye  babetas"})
    lista = r.get_json()["obra"]["presupuestos"]
    assert [p["proveedor"] for p in lista] == ["Techos del Sur", "Cubiertas Norte", "Membranas Rápidas"]
    assert lista[0]["mas_barato"] and lista[2]["mas_rapido"] and lista[1]["mas_garantia"]
    assert lista[1]["sobre_el_menor_pct"] == 10 and lista[1]["detalle"] == "Incluye babetas" and lista[2]["importe"] == "1500000.50"
    assert post(f"/{obra}/presupuestos", {"proveedor": "Cuarto", "importe": "1"}).status_code == 409  # máximo 3

    # The neighbour sees the same comparison.
    visto = portal.vista_portal(db.session, portal.token(t.id, "5491155554401"))["portal"]["lugares"][0]["obras"][0]["presupuestos"]
    assert [p["proveedor"] for p in visto] == [p["proveedor"] for p in lista]

    quitar = lista[2]["id"]
    assert post(f"/{obra}/presupuestos/{quitar}/quitar").status_code == 201
    r = post(f"/{obra}/presupuestos/votar")
    assert r.status_code == 201
    assert [o["texto"] for o in r.get_json()["votacion"]["opciones"]] == ["Techos del Sur", "Cubiertas Norte"] and r.get_json()["obra"]["votacion_id"]
    assert post(f"/{obra}/presupuestos/votar").status_code == 409
    assert post(f"/{obra}/presupuestos/{lista[1]['id']}/quitar").status_code == 409  # ya en votación

    r = post(f"/{obra}/presupuestos/{lista[1]['id']}/elegir")
    hecho = r.get_json()["obra"]
    assert r.status_code == 201 and hecho["proveedor"] == "Cubiertas Norte" and hecho["presupuesto"] == "1320000.00"
    assert [p["elegido"] for p in hecho["presupuestos"]] == [False, True]
    assert post(f"/{obra}/presupuestos/{lista[0]['id']}/elegir").status_code == 409
    assert post(f"/{obra}/presupuestos", {"proveedor": "Tarde", "importe": "1"}).status_code == 409
