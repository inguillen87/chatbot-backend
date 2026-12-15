"""Payment receipts: numbered, amount in words, balance after the payment, voided ones still print."""
import pytest

from models import TenantProfile, db
from services import comunidades as service
from services import comunidades_expensas as expensas
from services import comunidades_recibos as recibos
from tests.test_comunidades_vida import _torre, panel  # noqa: F401  (fixtures)
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)


@pytest.mark.parametrize("numero, texto", [
    (0, "cero"), (1, "un"), (15, "quince"), (21, "veintiún"), (30, "treinta"), (45, "cuarenta y cinco"), (100, "cien"),
    (101, "ciento un"), (500, "quinientos"), (1000, "mil"), (1001, "mil un"), (21000, "veintiún mil"),
    (100000, "cien mil"), (305595, "trescientos cinco mil quinientos noventa y cinco"),
    (1000000, "un millón"), (3705000, "tres millones setecientos cinco mil"), (2000000, "dos millones")])
def test_numbers_in_words(numero, texto):
    assert recibos.en_letras(numero) == texto


def test_amount_in_words_for_receipts():
    assert recibos.importe_en_letras("305595.04") == "Trescientos cinco mil quinientos noventa y cinco pesos con 04/100"
    assert recibos.importe_en_letras("1") == "Un peso con 00/100"
    assert recibos.importe_en_letras("2000000") == "Dos millones de pesos con 00/100"
    assert recibos.importe_en_letras("85.5", "USD") == "Ochenta y cinco dólares con 50/100"


def test_a_receipt_carries_number_payer_and_balance(panel):
    first, second, torre, ids = _torre()
    pago = expensas.registrar_pago(db.session, first, torre, {"unidad": "U1", "importe": "85000.50", "medio": "efectivo"})["pago"]
    hecho = recibos.recibo(db.session, first, torre, pago["id"])["recibo"]
    assert hecho["numero"] == f"R-{torre:04d}-{pago['id']:07d}" and hecho["titulares"] == ["Ana Demo"]
    assert (hecho["unidad"], hecho["importe"], hecho["estado"], hecho["saldo_despues"]) == ("U1", "85000.50", "registrado", "-85000.50")
    assert hecho["importe_letras"] == "Ochenta y cinco mil pesos con 50/100"
    with pytest.raises(service.ComunidadError):
        recibos.recibo(db.session, second, torre, pago["id"])
    expensas.anular_pago(db.session, first, torre, pago["id"])
    assert recibos.recibo(db.session, first, torre, pago["id"])["recibo"]["estado"] == "anulado"

    db.session.commit()
    q = "?tenant_slug=" + db.session.get(TenantProfile, first).slug
    resp = panel.client.get(f"/api/v1/comunidades/{torre}/expensas/pagos/{pago['id']}/recibo" + q, headers=panel.auth)
    assert resp.status_code == 200 and resp.get_json()["recibo"]["numero"].startswith("R-")
