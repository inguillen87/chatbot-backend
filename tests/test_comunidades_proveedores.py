"""Suppliers and invoices: approve before charging, never the same invoice twice, read from a photo."""
import io
import json

import pytest

from models import TenantProfile, db
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_expensas as expensas
from services import comunidades_proveedores as prov
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def _torre():
    first, second = [row.id for row in TenantProfile.query.order_by(TenantProfile.id).limit(2)]
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Facturas"}).id
    service.cargar_unidades(db.session, first, torre, [{"codigo": "A", "coeficiente": "50"}, {"codigo": "B", "coeficiente": "50"}])
    return first, second, torre


def test_cuit_check_digit():
    assert prov.cuit_valido("30-71234567-1") == "30712345671"
    assert prov.cuit_valido("30-71234567-2") is None and prov.cuit_valido("123") is None


def test_an_invoice_is_approved_then_charged_once(panel):
    first, second, torre = _torre()
    ascensores = {"nombre": "Ascensores Sur SRL", "cuit": "30-71234567-1", "rubro": "ascensores"}
    with pytest.raises(service.ComunidadError, match="proveedor_cuit_invalido"):
        prov.guardar_proveedor(db.session, first, {**ascensores, "cuit": "30-71234567-2"})
    factura = prov.cargar_factura(db.session, first, torre, {"proveedor": ascensores, "numero": "0003-00001234", "fecha": "2026-12-05",
                                                            "concepto": "Abono de diciembre", "importe": "380000"})["factura"]
    assert (factura["estado"], factura["rubro"], factura["cuit"]) == ("pendiente", "ascensores", "30712345671")
    assert prov.guardar_proveedor(db.session, first, {"nombre": "Otro nombre", "cuit": "30712345671"})["existente"] is True
    with pytest.raises(service.ComunidadError, match="factura_repetida"):
        prov.cargar_factura(db.session, first, torre, {"proveedor_id": factura["proveedor_id"], "numero": "0003 - 00001234".replace(" ", ""),
                                                       "concepto": "x", "importe": "1"})
    with pytest.raises(service.ComunidadError):
        prov.cargar_factura(db.session, second, torre, {"proveedor_id": factura["proveedor_id"], "numero": "1", "concepto": "x", "importe": "1"})

    lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-12"})["liquidacion"]["id"]
    with pytest.raises(service.ComunidadError, match="factura_no_aprobada"):
        prov.imputar(db.session, first, torre, factura["id"], lid)
    with pytest.raises(service.ComunidadError, match="factura_motivo_requerido"):
        prov.revisar(db.session, first, torre, factura["id"], "rechazar")
    prov.revisar(db.session, first, torre, factura["id"], "aprobar", autor_id=7)
    with pytest.raises(service.ComunidadError, match="factura_ya_revisada"):
        prov.revisar(db.session, first, torre, factura["id"], "aprobar")
    hecho = prov.imputar(db.session, first, torre, factura["id"], lid)
    assert hecho["factura"]["estado"] == "imputada"
    gasto = hecho["liquidacion"]["gastos"][0]
    assert (gasto["proveedor"], gasto["comprobante"], gasto["importe"], gasto["rubro"]) == ("Ascensores Sur SRL", "Factura 0003-00001234", "380000.00", "ascensores")
    # Removing the expense from the draft returns the invoice to «approved», ready to charge again.
    expensas.quitar_gasto(db.session, first, torre, lid, gasto["id"])
    assert prov.facturas(db.session, first, torre)["facturas"][0]["estado"] == "aprobada"


def test_reading_a_photo_suggests_fields_and_stores_nothing():
    modelo = lambda contenido, prompt: json.dumps({"proveedor": "Limpieza Total SA", "cuit": "30-71234567-1", "numero": "0001-00000077",
                                                   "fecha": "2026-12-02", "vencimiento": None, "concepto": "Limpieza mensual", "total": "215000.50"})
    leido = prov.leer_factura(b"\xff\xd8\xff foto", analizar=modelo)["sugerido"]
    assert leido == {"proveedor": "Limpieza Total SA", "cuit": "30712345671", "numero": "0001-00000077", "fecha": "2026-12-02",
                     "concepto": "Limpieza mensual", "importe": "215000.50"}
    solo_texto = prov.leer_factura(b"\xff\xd8\xff", analizar=lambda c, p: "FACTURA B 0003-00001234 CUIT 30-71234567-1 Fecha 05/12/2026 TOTAL $ 380.000,00")
    assert solo_texto["sugerido"]["importe"] == "380000.00" and solo_texto["sugerido"]["numero"] == "0003-00001234"
    with pytest.raises(service.ComunidadError, match="factura_archivo_invalido"):
        prov.leer_factura(b"")


def test_panel_routes(panel, monkeypatch):
    import services.vision_fallback_service as vision
    monkeypatch.setattr(vision, "analyze_image_text", lambda contenido, prompt=None: "TOTAL $ 1.500,00 0002-00000009")
    first, _, torre = _torre()
    db.session.commit()
    q = "?tenant_slug=" + db.session.get(TenantProfile, first).slug
    client = panel.client
    resp = client.post(f"/api/v1/comunidades/{torre}/facturas/leer" + q, headers=panel.auth,
                       data={"archivo": (io.BytesIO(b"\xff\xd8\xff"), "f.jpg")}, content_type="multipart/form-data")
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["sugerido"] == {"numero": "0002-00000009", "importe": "1500.00"}
    alta = client.post(f"/api/v1/comunidades/{torre}/facturas" + q, headers=panel.auth,
                       json={"proveedor": {"nombre": "Vidrios Demo"}, "numero": "0002-00000009", "concepto": "Vidrio palier", "importe": "1500"})
    assert alta.status_code == 201, alta.get_json()
    fid = alta.get_json()["factura"]["id"]
    assert client.post(f"/api/v1/comunidades/{torre}/facturas/{fid}/rechazar" + q, headers=panel.auth, json={"motivo": "Precio no acordado"}).status_code == 201
    listado = client.get(f"/api/v1/comunidades/{torre}/facturas" + q, headers=panel.auth).get_json()
    assert listado["facturas"][0]["estado"] == "rechazada" and listado["para_aprobar"] == 0
    assert client.get("/api/v1/comunidades/proveedores" + q, headers=panel.auth).get_json()["proveedores"][0]["nombre"] == "Vidrios Demo"
