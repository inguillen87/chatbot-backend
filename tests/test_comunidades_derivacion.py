"""«Hablar con alguien» reaches a person: a consultation in the inbox, the chat added to it, the assistant quiet."""
from datetime import date

from models import MunicipioTicket, TicketComentario, db
from services import comunidades_conversacion as chat
from services import comunidades_meta as canal
from tests.test_comunidades_vida import _torre, panel  # noqa: F401  (fixtures)
from tests.test_meta_credential_admin import http, environment  # noqa: F401  (fixtures)

HOY = date(2026, 12, 14)
LEO = "5491155550103"


def test_talking_to_a_person_opens_a_consultation_the_team_can_answer(panel):
    first, _, torre, ids = _torre()
    pedido = chat.responder_por_telefono(db.session, first, LEO, "quiero hablar con alguien de la administración", hoy=HOY)
    ticket_id = pedido["estado"]["derivado"]
    ticket = db.session.get(MunicipioTicket, ticket_id)
    assert pedido["derivar"] is True and "le avisé a la administración" in pedido["mensajes"][0]["texto"]
    assert (ticket.categoria, ticket.canal_ingreso, ticket.telefono_vecino) == ("Administración", "WhatsApp", LEO)

    primero = canal._con_la_administracion(first, ticket_id, pedido["estado"], "Necesito una copia del reglamento", "text")
    assert primero["mensajes"][0]["texto"].startswith("Recibido ✅") and primero["estado"]["avisado"] is True
    segundo = canal._con_la_administracion(first, ticket_id, primero["estado"], "Si puede ser en PDF", "text")
    assert segundo["mensajes"] == []
    textos = [c.comentario for c in TicketComentario.query.filter_by(municipio_ticket_id=ticket_id).order_by(TicketComentario.id)]
    assert textos[-2:] == ["Necesito una copia del reglamento", "Si puede ser en PDF"]

    assert canal._con_la_administracion(first, ticket_id, segundo["estado"], "vecino_saldo", "interactive") is None
    assert canal._con_la_administracion(first, ticket_id, segundo["estado"], "Menú", "text")["estado"] == {}
    assert canal._con_la_administracion(first + 999, ticket_id, segundo["estado"], "hola", "text") is None
    ticket.estado = "resuelto"
    assert canal._con_la_administracion(first, ticket_id, segundo["estado"], "hola", "text") is None


def test_a_payment_receipt_lands_in_the_inbox(panel):
    first, _, torre, ids = _torre()
    antes = MunicipioTicket.query.filter_by(tenant_id=first, categoria="Administración").count()
    hecho = chat.responder(db.session, first, torre, ids["U3"], "", {"paso": "comprobante"}, hoy=HOY,
                          foto="whatsapp-media:77")
    assert "ya tiene tu comprobante (número" in hecho["mensajes"][0]["texto"] and hecho["derivar"] is False
    assert MunicipioTicket.query.filter_by(tenant_id=first, categoria="Administración").count() == antes + 1

    simulado = chat.responder(db.session, first, torre, ids["U3"], "quiero hablar con una persona", {}, simular=True, hoy=HOY)
    assert "En la cuenta real" in simulado["mensajes"][0]["texto"] and simulado["derivar"] is False


def test_a_whatsapp_photo_becomes_a_private_attachment_of_the_claim(panel):
    from models import ArchivoAdjunto
    first, _, torre, ids = _torre()
    ref = "r2-private://bucket/private-attachments/" + "a" * 32 + "/tenants/demo/attachments/" + "c" * 32 + ".jpg"
    paso = chat.responder_por_telefono(db.session, first, LEO, "", foto=ref, hoy=HOY)
    assert paso["mensajes"][0]["texto"].startswith("Recibí la foto") and paso["estado"]["foto"] == ref
    hecho = chat.responder_por_telefono(db.session, first, LEO, "Se cayó un pedazo de mampostería en la entrada", paso["estado"], hoy=HOY)
    assert "con tu foto" in hecho["mensajes"][0]["texto"]
    ticket = MunicipioTicket.query.filter_by(tenant_id=first).order_by(MunicipioTicket.id.desc()).first()
    assert ticket.foto_url_directa is None  # never exposed as a public URL
    adjunto = ArchivoAdjunto.query.filter_by(municipio_ticket_id=ticket.id).one()
    assert (adjunto.url, adjunto.tipo, adjunto.mime) == (ref, "whatsapp_foto", "image/jpeg")

    pedido = chat.responder_por_telefono(db.session, first, LEO, "quiero hablar con alguien", hoy=HOY)
    ticket_id = pedido["estado"]["derivado"]
    canal._con_la_administracion(first, ticket_id, pedido["estado"], "", "image", foto=ref)
    assert ArchivoAdjunto.query.filter_by(municipio_ticket_id=ticket_id).count() == 1
    assert TicketComentario.query.filter_by(municipio_ticket_id=ticket_id).order_by(TicketComentario.id.desc()).first().comentario == "(Foto adjunta)"
