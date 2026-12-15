"""«Cuentas claras»: each expense with its receipt, for every owner, through one signed link."""
import io

import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_conversacion as conversacion
from services import comunidades_cuentas as cuentas
from services import comunidades_expensas as expensas
from services import comunidades_proveedores as prov
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)

PDF = b"%PDF-1.4 factura"


class Storage:
    def __init__(self):
        self.objects = {}

    def generate_key(self, filename, slug):
        return f"private-attachments/x/tenants/{slug}/attachments/{len(self.objects)}{filename[-4:]}"

    def upload_file_with_key(self, file_obj, key, mime):
        self.objects[key] = (file_obj.read(), mime)
        return "r2-private://bucket/" + key


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def _torre():
    first, second = [row.id for row in TenantProfile.query.order_by(TenantProfile.id).limit(2)]
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Clara"}).id
    service.cargar_unidades(db.session, first, torre, [{"codigo": "U1", "coeficiente": "60"}, {"codigo": "U2", "coeficiente": "40"}])
    service.cargar_personas(db.session, first, torre, [{"nombre": "Zulema Secreta", "unidad": "U1", "telefono": "5491155550177"}])
    return first, second, torre


def test_each_expense_with_its_receipt_and_approval(panel):
    first, second, torre = _torre()
    storage = Storage()
    lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-11", "vencimiento": "2026-12-10"})["liquidacion"]["id"]
    factura = prov.cargar_factura(db.session, first, torre, {"proveedor": {"nombre": "Ascensores Sur"}, "numero": "A-0001-00000077",
        "fecha": "2026-11-20", "concepto": "Abono ascensor", "rubro": "ascensores", "importe": "90000"})["factura"]
    with pytest.raises(service.ComunidadError, match="comprobante_archivo_invalido"):
        cuentas.adjuntar_a_factura(db.session, first, torre, factura["id"], b"MZ ejecutable", storage=storage)
    with pytest.raises(service.ComunidadError, match="comunidad_no_encontrada"):
        cuentas.adjuntar_a_factura(db.session, second, torre, factura["id"], PDF, storage=storage)
    cuentas.adjuntar_a_factura(db.session, first, torre, factura["id"], PDF, storage=storage)
    prov.revisar(db.session, first, torre, factura["id"], "aprobar", autor_id=1)
    prov.imputar(db.session, first, torre, factura["id"], lid)
    luz = expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Luz de espacios comunes", "rubro": "servicios",
                                                                   "proveedor": "Edenor", "importe": "10000"})
    gid = [g for g in expensas.ver_liquidacion(db.session, first, torre, lid)["liquidacion"]["gastos"] if g["concepto"].startswith("Luz")][0]["id"]
    cuentas.adjuntar_a_gasto(db.session, first, torre, gid, b"\xff\xd8\xff foto", storage=storage)
    cuentas.adjuntar_a_gasto(db.session, first, torre, gid, PDF, storage=storage)  # a draft can still swap it
    db.session.commit()
    assert all(g["con_comprobante"] for g in expensas.ver_liquidacion(db.session, first, torre, lid)["liquidacion"]["gastos"])
    assert prov.facturas(db.session, first, torre)["facturas"][0]["con_comprobante"] is True
    token = cuentas.token(first, torre)

    # Nothing is shown before the month is issued.
    vista = cuentas.vista(db.session, token)["cuentas"]
    assert vista["mes"] is None and vista["periodos"] == []
    expensas.emitir(db.session, first, torre, lid)
    db.session.commit()

    vista = cuentas.vista(db.session, token)["cuentas"]
    gastos = vista["mes"]["gastos"]
    assert [g["concepto"] for g in gastos] == ["Abono ascensor", "Luz de espacios comunes"]  # biggest first
    assert gastos[0]["factura"]["numero"] == "A-0001-00000077" and gastos[0]["factura"]["aprobada_en"]
    assert all(g["con_comprobante"] for g in gastos) and vista["mes"]["con_comprobante"] == 2
    texto = str(vista)
    assert "Zulema" not in texto and "5491155550177" not in texto and "r2-private" not in texto and "U1" not in texto

    with pytest.raises(service.ComunidadError, match="comprobante_ya_cargado"):
        cuentas.adjuntar_a_gasto(db.session, first, torre, gid, PDF, storage=storage)
    for malo in ("x" * 30, token[:-2] + "aa", cuentas.token(second, torre), None):
        with pytest.raises(service.ComunidadError, match="enlace_no_valido"):
            cuentas.vista(db.session, malo)
    with pytest.raises(service.ComunidadError, match="periodo_no_encontrado"):
        cuentas.vista(db.session, token, "2020-01")

    # Public routes: no session needed, never cached.
    response = panel.client.get(f"/api/v1/comunidades/cuentas/{token}")
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    assert response.get_json()["cuentas"]["mes"]["total"] == "100000.00"
    assert panel.client.get("/api/v1/comunidades/cuentas/nada-que-ver-aca").status_code == 404
    enlace = panel.client.get(f"/api/v1/comunidades/{torre}/cuentas/enlace?tenant_slug="
                       + TenantProfile.query.get(first).slug, headers=panel.auth)
    assert enlace.status_code == 200 and enlace.get_json()["url"].endswith("/cuentas/" + token)

    # The neighbour asking «¿en qué se gastó?» gets the biggest expenses and the link.
    unidad = [u for u in service.detalle(db.session, first, torre)["unidades"] if u["codigo"] == "U1"][0]["id"]
    respuesta = conversacion.responder(db.session, first, torre, unidad, "en qué se gastó", simular=True)
    texto = " ".join(m["texto"] for m in respuesta["mensajes"])
    assert "Abono ascensor" in texto and "/cuentas/" + token in texto


def test_upload_route_and_employee_scope(panel, monkeypatch):
    first, _second, torre = _torre()
    storage = Storage()
    monkeypatch.setattr("services.private_attachment_storage.private_attachment_storage", lambda: storage)
    lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-11"})["liquidacion"]["id"]
    expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Seguro", "importe": "500"})
    gid = expensas.ver_liquidacion(db.session, first, torre, lid)["liquidacion"]["gastos"][0]["id"]
    db.session.commit()
    slug = TenantProfile.query.get(first).slug
    response = panel.client.post(f"/api/v1/comunidades/{torre}/gastos/{gid}/comprobante?tenant_slug={slug}", headers=panel.auth,
                          data={"archivo": (io.BytesIO(PDF), "f.pdf")}, content_type="multipart/form-data")
    assert response.status_code == 201, response.get_json()
    assert list(storage.objects.values()) == [(PDF, "application/pdf")]
    sin_archivo = panel.client.post(f"/api/v1/comunidades/{torre}/gastos/{gid}/comprobante?tenant_slug={slug}", headers=panel.auth)
    assert sin_archivo.status_code == 400
