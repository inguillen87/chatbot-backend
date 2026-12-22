"""Historial de cambios: every change from the panel leaves who, what and when."""
import pytest

from models import AuditEvent, TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    http.t = t
    http.mirador = service.crear_comunidad(db.session, t.id, {"nombre": "Edificio Mirador", "tipo": "consorcio"}).id
    service.cargar_unidades(db.session, t.id, http.mirador, [{"codigo": "3B"}])
    db.session.commit()
    http.q = f"?tenant_slug={t.slug}"
    return http


def test_cada_cambio_deja_quien_que_y_cuando_sin_el_contenido(panel):
    base = f"/api/v1/comunidades/{panel.mirador}"
    assert panel.client.post(f"{base}/avisos{panel.q}", headers=panel.auth,
                             json={"titulo": "Corte de agua", "cuerpo": "El martes de 9 a 13."}).status_code in (200, 201)
    assert panel.client.post(f"{base}/encomiendas{panel.q}", headers=panel.auth,
                             json={"unidad": "3B", "descripcion": "caja"}).status_code in (200, 201)
    # A read and a rejected write leave nothing.
    panel.client.get(f"{base}/expensas{panel.q}", headers=panel.auth)
    assert panel.client.post(f"{base}/avisos{panel.q}", headers=panel.auth, json={"titulo": ""}).status_code >= 400
    vista = panel.client.get(f"/api/v1/comunidades/historial{panel.q}", headers=panel.auth).get_json()
    assert [c["accion"] for c in vista["cambios"]] == ["Registró un paquete", "Publicó un aviso"]
    assert all(c["comunidad"] == "Edificio Mirador" and c["cuando"] and c["quien"] for c in vista["cambios"])
    assert "Corte de agua" not in str([(e.event_type, e.details) for e in AuditEvent.query.all()])
    otra = panel.client.get(f"/api/v1/comunidades/historial{panel.q}&comunidad_id=999999", headers=panel.auth).get_json()
    assert otra["cambios"] == []


def test_una_accion_sin_nombre_propio_se_lee_igual():
    from services.comunidades_historial import _accion
    assert _accion("comunidad_moderar_oficio") == "Moderar oficio"
    assert _accion("comunidad_pago_registrado") == "Registró un pago"
