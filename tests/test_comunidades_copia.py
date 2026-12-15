"""Copying communities to a new administration: everything remapped, nothing shared, never twice."""
from models import TenantProfile, db
from models_comunidades import ComunidadCargo, ComunidadPago, ComunidadPersona, ComunidadUnidad
from services import comunidades as service
from services import comunidades_copia as copia
from services import comunidades_expensas as expensas
from tests.test_comunidades_vida import _torre, panel  # noqa: F401  (fixtures)
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


def test_a_community_is_copied_whole_into_another_organization(panel):
    first, second, torre, ids = _torre()
    lid = expensas.abrir_liquidacion(db.session, first, torre, {"periodo": "2026-12", "vencimiento": "2026-12-20"})["liquidacion"]["id"]
    expensas.agregar_gasto(db.session, first, torre, lid, {"concepto": "Limpieza", "rubro": "limpieza", "importe": "100000"})
    expensas.emitir(db.session, first, torre, lid)
    expensas.registrar_pago(db.session, first, torre, {"unidad": "U1", "importe": "1000", "medio": "efectivo"})

    hecho = copia.copiar(db.session, first, second, [torre])
    nueva = hecho["copiadas"][0]["destino"]
    assert nueva != torre and hecho["filas"] > 0
    original = expensas.cuenta_corriente(db.session, first, torre)
    copiada = expensas.cuenta_corriente(db.session, second, nueva)
    assert [(f["unidad"], f["saldo"]) for f in copiada["unidades"]] == [(f["unidad"], f["saldo"]) for f in original["unidades"]]
    # Nothing of the copy points back to the source organization.
    for modelo in (ComunidadUnidad, ComunidadPersona, ComunidadCargo, ComunidadPago):
        assert all(r.tenant_id == second for r in modelo.query.filter_by(comunidad_id=nueva))
    assert ComunidadPago.query.filter_by(comunidad_id=nueva).first().registrado_por is None

    assert copia.copiar(db.session, first, second, [torre])["copiadas"] == []  # never twice

    db.session.commit()
    destino = db.session.get(TenantProfile, second).slug
    origen = db.session.get(TenantProfile, first).slug
    resp = panel.client.post(f"/api/v1/comunidades/copiar?tenant_slug={destino}", json={"origen": origen}, headers=panel.auth)
    assert resp.status_code == 201, resp.get_json()
    assert {c["nombre"] for c in resp.get_json()["copiadas"]} == set()  # already copied above
