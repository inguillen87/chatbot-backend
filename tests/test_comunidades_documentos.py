"""Documents and agenda: the panel uploads and schedules, neighbours open, subscribe and ask the assistant."""
import io

import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_conversacion as conversacion
from services import comunidades_cuentas as cuentas
from services import comunidades_portal as portal
from services.comunidades import hoy_local
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)

PDF = b"%PDF-1.4 reglamento"


class Guardado:
    def generate_key(self, nombre, slug):
        return f"{slug}/{nombre}"

    def upload_file_with_key(self, archivo, key, mime):
        return f"r2-private://bucket/{key}"


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_documentos_y_agenda(panel, monkeypatch):
    t = TenantProfile.query.order_by(TenantProfile.id).first()
    torre = service.crear_comunidad(db.session, t.id, {"nombre": "Torre Docs"}).id
    service.cargar_unidades(db.session, t.id, torre, [{"codigo": "U1"}])
    service.cargar_personas(db.session, t.id, torre, [{"nombre": "Ana Ejemplo", "unidad": "U1", "telefono": "5491155551101"}])
    db.session.commit()
    q = f"?tenant_slug={t.slug}"
    base = f"/api/v1/comunidades/{torre}"
    monkeypatch.setattr("services.private_attachment_storage.private_attachment_storage", lambda: Guardado())

    r = panel.client.post(f"{base}/documentos{q}", headers=panel.auth, content_type="multipart/form-data",
                          data={"titulo": "Reglamento de copropiedad", "categoria": "reglamento", "archivo": (io.BytesIO(PDF), "r.pdf")})
    assert r.status_code == 201 and r.get_json()["documento"]["tipo"] == "pdf"
    reglamento = r.get_json()["documento"]["id"]
    r = panel.client.post(f"{base}/documentos{q}", headers=panel.auth, content_type="multipart/form-data",
                          data={"titulo": "Contrato del encargado", "categoria": "contratos", "visible": "no", "archivo": (io.BytesIO(PDF), "c.pdf")})
    privado = r.get_json()["documento"]["id"]
    r = panel.client.post(f"{base}/documentos{q}", headers=panel.auth, content_type="multipart/form-data",
                          data={"titulo": "Virus", "archivo": (io.BytesIO(b"MZ\x90\x00"), "x.exe")})
    assert r.status_code == 400

    manana = (hoy_local().toordinal() + 1)
    from datetime import date
    dia = date.fromordinal(manana).isoformat()
    r = panel.client.post(f"{base}/agenda{q}", headers=panel.auth,
                          json={"titulo": "Asamblea ordinaria", "tipo": "asamblea", "inicio": f"{dia}T19:00", "fin": f"{dia}T21:00", "lugar": "SUM"})
    assert r.status_code == 201 and r.get_json()["evento"]["hora"] == "19:00"
    assert panel.client.post(f"{base}/agenda{q}", headers=panel.auth, json={"titulo": "Mal", "inicio": f"{dia}T19:00", "fin": f"{dia}T18:00"}).status_code == 400
    agenda = panel.client.get(f"{base}/agenda{q}", headers=panel.auth).get_json()
    assert agenda["calendario"].endswith(".ics") and agenda["eventos"][0]["titulo"] == "Asamblea ordinaria"

    ics = panel.client.get(f"/api/v1/comunidades/calendario/{cuentas.token(t.id, torre)}.ics")
    assert ics.status_code == 200 and ics.mimetype == "text/calendar"
    texto = ics.get_data(as_text=True)
    assert "BEGIN:VCALENDAR" in texto and "Asamblea ordinaria" in texto and "LOCATION:SUM" in texto
    assert panel.client.get("/api/v1/comunidades/calendario/xxxxxxxxxxxxxxx.ics").status_code == 404

    token = portal.token(t.id, "5491155551101")
    lugar = portal.vista_portal(db.session, token)["portal"]["lugares"][0]
    assert [d["titulo"] for d in lugar["documentos"]] == ["Reglamento de copropiedad"]
    assert lugar["eventos"][0]["tipo"] == "asamblea" and lugar["calendario"].endswith(".ics")
    monkeypatch.setattr("services.comunidades_cuentas.abrir_archivo", lambda ref: "https://firmado.example/doc")
    assert panel.client.get(f"/api/v1/comunidades/vecino/{token}/documentos/{torre}/{reglamento}").status_code == 200
    assert panel.client.get(f"/api/v1/comunidades/vecino/{token}/documentos/{torre}/{privado}").status_code == 404

    decir = lambda texto: conversacion.responder_por_telefono(db.session, t.id, "5491155551101", texto)["mensajes"][0]["texto"]
    assert "Reglamento de copropiedad" in decir("¿dónde está el reglamento?") and "Contrato" not in decir("¿dónde está el reglamento?")
    assert "19:00 h: Asamblea ordinaria (SUM)" in decir("¿cuándo es la asamblea?")

    r = panel.client.post(f"{base}/documentos/{reglamento}/archivar{q}", headers=panel.auth)
    assert r.status_code == 201
    assert portal.vista_portal(db.session, token)["portal"]["lugares"][0]["documentos"] == []
