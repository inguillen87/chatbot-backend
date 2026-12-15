"""Sanctions and the council's read-only link: what it shows, what it never shows, and revocation."""
import json

import pytest

from models import TenantProfile, db
from models_comunidades import ComunidadEnlaceConsejo
from routes.comunidades_routes import comunidades_bp
from services import comunidades as service
from services import comunidades_expensas as expensas
from services import comunidades_operacion as operacion
from services import comunidades_transparencia as transparencia
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.fixture
def panel(http):
    http.app.register_blueprint(comunidades_bp)
    http.auth = {"Authorization": "Bearer " + http.bearer}
    service.ensure_schema(db.engine)
    return http


def test_sanctions_council_link_and_receipt_links(panel):
    first, second = [row.id for row in TenantProfile.query.order_by(TenantProfile.id).limit(2)]
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Clara"}).id
    service.cargar_unidades(db.session, first, torre, [{"codigo": "U1", "coeficiente": "60"}, {"codigo": "U2", "coeficiente": "40"}])
    service.cargar_personas(db.session, first, torre, [{"nombre": "Zulema Secreta", "unidad": "U1", "telefono": "5491155550177", "email": "z@example.test"}])
    lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-11", "vencimiento": "2026-12-01"})["liquidacion"]["id"]
    for bad in ("http://inseguro.test/a.pdf", "javascript:alert(1)", "https://x", "https://a.test/<script>"):
        with pytest.raises(service.ComunidadError, match="gasto_campo_invalido"):
            expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "x", "importe": "1", "comprobante_url": bad})
    expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Seguro", "rubro": "seguros", "importe": "1000",
                           "comprobante": "FC-A-1", "comprobante_url": "https://docs.example.test/factura-1.pdf"})
    expensas.emitir(db.session, first, torre, lid)
    expensas.registrar_pago(db.session, first, torre, {"unidad": "U1", "importe": "600"})
    operacion.registrar_reclamo(db.session, first, torre, {"asunto": "Portón roto", "unidad": "U1"})
    operacion.publicar_aviso(db.session, first, torre, {"titulo": "Asamblea", "cuerpo": "El lunes."})

    multa = transparencia.registrar_sancion(db.session, first, torre, {"unidad": "u2", "tipo": "multa", "motivo": "Ruidos después de las 23", "importe": "5000"})["sancion"]
    assert (multa["unidad"], multa["importe"], multa["estado"]) == ("U2", "5000.00", "vigente")
    transparencia.registrar_sancion(db.session, first, torre, {"unidad": "U1", "motivo": "Mascota sin correa"})
    for bad in ({"unidad": "U1"}, {"unidad": "U1", "motivo": "x", "tipo": "expulsion"}, {"unidad": "U1", "motivo": "x", "tipo": "multa"},
                {"unidad": "U1", "motivo": "x", "importe": "10"}, {"unidad": "U1", "motivo": "x", "fecha": "2999-01-01"}):
        with pytest.raises(service.ComunidadError, match="sancion_campo_invalido"):
            transparencia.registrar_sancion(db.session, first, torre, bad)
    with pytest.raises(service.ComunidadError):
        transparencia.registrar_sancion(db.session, second, torre, {"unidad": "U1", "motivo": "x"})
    assert transparencia.anular_sancion(db.session, first, torre, multa["id"])["sancion"]["estado"] == "anulada"
    with pytest.raises(service.ComunidadError, match="sancion_no_encontrada"):
        transparencia.anular_sancion(db.session, second, torre, multa["id"])
    assert len(transparencia.sanciones(db.session, first, torre)) == 2 and transparencia.sanciones(db.session, second, torre) == []

    with pytest.raises(service.ComunidadError, match="comunidad_no_encontrada"):
        transparencia.crear_enlace_consejo(db.session, second, torre)
    viejo = transparencia.crear_enlace_consejo(db.session, first, torre)["token"]
    token = transparencia.crear_enlace_consejo(db.session, first, torre)["token"]
    db.session.commit()
    stored = ComunidadEnlaceConsejo.query.filter_by(estado="activo").one()
    assert token not in stored.token_hash and len(stored.token_hash) == 64 and len(token) >= 40
    for dead in (viejo, "x" * 43, "", None, token + "a"):
        with pytest.raises(service.ComunidadError, match="enlace_no_valido"):
            transparencia.vista_consejo(db.session, dead)
    vista = transparencia.vista_consejo(db.session, token)["consejo"]
    assert vista["comunidad"] == "Torre Clara" and vista["cobranza"]["cobranza_pct"] == "60.0" and vista["cobranza"]["a_cobrar"] == "400.00"
    assert [{k: v for k, v in g.items() if k != "id"} for g in vista["mes"]["gastos"]] == [{"concepto": "Seguro", "rubro": "seguros",
        "proveedor": None, "comprobante": "FC-A-1", "comprobante_url": "https://docs.example.test/factura-1.pdf", "importe": "1000.00",
        "con_comprobante": True}]
    assert vista["cuentas_token"]
    assert vista["reclamos"]["abiertos_total"] == 1 and vista["reclamos"]["abiertos"][0]["asunto"] == "Portón roto"
    assert vista["avisos"][0]["titulo"] == "Asamblea" and vista["historial"] == [{"periodo": "2026-11", "total": "1000.00"}]
    # Nobody is exposed: no names, phones, emails, unit codes with debt, or sanctions.
    plano = json.dumps(vista, ensure_ascii=False)
    for secreto in ("Zulema", "5491155550177", "z@example", "Ruidos", "Mascota", "titular", "U2"):
        assert secreto not in plano

    q = "?tenant_slug=" + db.session.get(TenantProfile, first).slug
    public = panel.client.get(f"/api/v1/comunidades/consejo/{token}")
    assert public.status_code == 200 and public.headers["Cache-Control"] == "no-store" and "noindex" in public.headers["X-Robots-Tag"]
    assert public.get_json()["consejo"]["comunidad"] == "Torre Clara"
    assert panel.client.get("/api/v1/comunidades/consejo/" + "y" * 43).status_code == 404
    assert panel.client.post(f"/api/v1/comunidades/{torre}/consejo/enlace").status_code in (401, 403)
    assert panel.client.get(f"/api/v1/comunidades/{torre}/transparencia" + q, headers=panel.auth).get_json()["enlace_consejo_activo"] is True
    assert panel.client.post(f"/api/v1/comunidades/{torre}/consejo/enlace/revocar" + q, headers=panel.auth).status_code == 201
    assert panel.client.get(f"/api/v1/comunidades/consejo/{token}").status_code == 404


def test_a_fine_is_charged_once_with_the_next_statement(panel):
    first = TenantProfile.query.order_by(TenantProfile.id).first().id
    torre = service.crear_comunidad(db.session, first, {"nombre": "Torre Multa"}).id
    service.cargar_unidades(db.session, first, torre, [{"codigo": "U1", "coeficiente": "60"}, {"codigo": "U2", "coeficiente": "40"}])
    multa = transparencia.registrar_sancion(db.session, first, torre, {"unidad": "U2", "tipo": "multa", "motivo": "Ruidos", "importe": "5000"})["sancion"]
    nov = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-11", "vencimiento": "2026-12-10"})["liquidacion"]["id"]
    expensas.agregar_gasto(db.session, first, torre, nov, {"concepto": "Limpieza", "rubro": "limpieza", "importe": "1000"})
    borrador = expensas.ver_liquidacion(db.session, first, torre, nov)["liquidacion"]
    assert {c["unidad"]: c["multas"] for c in borrador["cargos"]} == {"U1": "0.00", "U2": "5000.00"}
    expensas.emitir(db.session, first, torre, nov)
    filas = {f["unidad"]: f for f in expensas.cuenta_corriente(db.session, first, torre)["unidades"]}
    assert (filas["U1"]["saldo"], filas["U2"]["saldo"]) == ("600.00", "5400.00")
    u2 = next(u for u in service.detalle(db.session, first, torre)["unidades"] if u["codigo"] == "U2")["id"]
    hoja = expensas.expensa_de_unidad(db.session, first, torre, nov, u2)["expensa"]
    assert (hoja["multas"], hoja["multas_detalle"][0]["motivo"], hoja["total_a_pagar"]) == ("5000.00", "Ruidos", "5400.00")
    with pytest.raises(service.ComunidadError, match="sancion_ya_liquidada"):
        transparencia.anular_sancion(db.session, first, torre, multa["id"])
    assert transparencia.sanciones(db.session, first, torre)[0]["liquidada"] is True

    dic = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-12", "vencimiento": "2027-01-10"})["liquidacion"]["id"]
    expensas.agregar_gasto(db.session, first, torre, dic, {"concepto": "Limpieza", "rubro": "limpieza", "importe": "1000"})
    assert all(c["multas"] == "0.00" for c in expensas.emitir(db.session, first, torre, dic)["liquidacion"]["cargos"])
