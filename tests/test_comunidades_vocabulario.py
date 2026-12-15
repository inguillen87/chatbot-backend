"""Each community type hears its own words: lots in a gated community, members and dues in a club."""
from models import db
from services import comunidades as service
from services import comunidades_conversacion as chat
from services import comunidades_vocabulario as voc
from tests.test_comunidades_vida import panel  # noqa: F401  (fixtures)
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)
from models import TenantProfile


def test_phrases_follow_the_community_type():
    texto = "Edificio Unidad Norte, unidad 3: estás al día. El edificio gastó $ 10 en expensas."
    assert voc.adaptar_texto(texto, "consorcio") == texto
    assert voc.adaptar_texto(texto, "barrio_cerrado", proteger=("Edificio Unidad Norte",)) == \
        "Edificio Unidad Norte, lote 3: estás al día. El barrio gastó $ 10 en expensas."
    assert voc.adaptar_texto(texto, "club", proteger=("Edificio Unidad Norte",)) == \
        "Edificio Unidad Norte, socio 3: estás al día. El club gastó $ 10 en cuotas."
    assert voc.adaptar_texto("Barrio X, unidad Lote 10: al día.", "barrio_cerrado", proteger=("Barrio X", "Lote 10")) == \
        "Barrio X, Lote 10: al día."
    once = voc.adaptar_texto(texto, "club")
    assert voc.adaptar_texto(once, "club") == once  # applying twice changes nothing
    botones = voc.adaptar_mensajes([{"texto": "x", "botones": [{"id": "vecino_saldo", "titulo": "Mis expensas"}]}], "club")
    assert botones[0]["botones"] == [{"id": "vecino_saldo", "titulo": "Mi cuota"}]


def test_a_club_member_hears_about_dues(panel):
    first = TenantProfile.query.order_by(TenantProfile.id).first().id
    club = service.crear_comunidad(db.session, first, {"nombre": "Club Ribera", "tipo": "club"}).id
    service.cargar_unidades(db.session, first, club, [{"codigo": "1043"}])
    service.cargar_personas(db.session, first, club, [{"nombre": "Sol Demo", "unidad": "1043", "telefono": "5491155550177"}])
    hola = chat.responder_por_telefono(db.session, first, "5491155550177", "hola")
    assert "Club Ribera" in hola["mensajes"][0]["texto"] and hola["mensajes"][0]["botones"][0]["titulo"] == "Mi cuota"
    saldo = chat.responder_por_telefono(db.session, first, "5491155550177", "vecino_saldo", hola["estado"])
    texto = " ".join(m["texto"] for m in saldo["mensajes"])
    assert "Club Ribera, socio 1043" in texto and "cuotas" in texto and "unidad" not in texto
