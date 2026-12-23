"""Store on the Conversa test number: buy, redeem points or donate from WhatsApp.

Off unless both ``META_TDF_SANDBOX_MARKET_FLOW_ID`` (the published «Tienda» Flow)
and ``META_TDF_SANDBOX_MARKET_TENANT_SLUG`` (whose published catalog it shows)
are set. The contact is the pilot's pseudonym; no number is stored here.

Commands: TIENDA (or DONAR, CANJEAR, COMPRAR) opens the form; the form adds to
the cart; LISTO sends it; PEDIDO shows the cart or how the last order is going.
"""
from __future__ import annotations

import json
import unicodedata

from flask import current_app, g

from models import TenantProfile
from services import marketplace_whatsapp_flow as market

FLOW_ID_KEY = "META_TDF_SANDBOX_MARKET_FLOW_ID"
TENANT_KEY = "META_TDF_SANDBOX_MARKET_TENANT_SLUG"
DRAFT_KEY = "META_TDF_SANDBOX_MARKET_FLOW_DRAFT"
LINK_KEY = "tdf_market_link"


def link_button(button: dict) -> dict:
    """Marks a reply that WhatsApp shows with one button opening a page."""
    return {LINK_KEY: button["url"], "label": button["label"], "body": button["body"]}


FLOW_MARKER = {"tdf_market": market.SCREEN_ID}
FLOW_CTA = "Abrir la tienda"
VOUCHER_URL = market.VOUCHER_URL
MENU_HINT = "🛍️ Escribí TIENDA para comprar, canjear tus puntos o donar."

_OPEN = {"tienda", "catalogo", "donar", "donacion", "donaciones", "canjear", "canje", "puntos", "comprar"}
_FINISH = {"listo", "terminar", "finalizar", "enviar pedido", "confirmar pedido"}
_STATUS = {"pedido", "mi pedido", "carrito", "mi carrito", "estado del pedido", "ver pedido"}
_EMPTY = {"vaciar", "vaciar pedido", "vaciar carrito", "borrar pedido"}
# Quick-reply buttons answer with one of these ids; each is a store command.
_BUTTONS = {"tienda:listo": "listo", "tienda:abrir": "tienda", "tienda:pedido": "pedido", "tienda:vaciar": "vaciar"}
SEND, KEEP, SHOW, EMPTY = (("tienda:listo", "Enviar pedido"), ("tienda:abrir", "Seguir eligiendo"),
                           ("tienda:pedido", "Ver pedido"), ("tienda:vaciar", "Vaciar pedido"))
MENU_KEY = "tdf_market_menu"


def menu(body: str, *choices: tuple[str, str]) -> dict:
    """A reply shown with up to three quick buttons; the text says the same in words."""
    return {MENU_KEY: tuple(choices), "body": body[:1024]}


def _plain(text):
    folded = unicodedata.normalize("NFD", str(text or "")).encode("ascii", "ignore").decode()
    return " ".join(folded.casefold().strip(" .!¡?¿").split())


def flow_id():
    value = current_app.config.get(FLOW_ID_KEY)
    return value if isinstance(value, str) and value.isdigit() else ""


def store_tenant():
    if getattr(g, "tdf_live_number", False) is True:
        return None  # the shop is a demonstration of the test number, never of an institution's own
    slug = current_app.config.get(TENANT_KEY)
    if not flow_id() or not isinstance(slug, str) or not slug.strip():
        return None
    tenant = TenantProfile.query.filter_by(slug=slug.strip()).first()
    return tenant if tenant is not None and tenant.is_active is True else None


def enabled():
    return store_tenant() is not None


def belongs_to(slug):
    """The store is only advertised in an organization's own menu.

    On a shared test number (Conversa TDF hosting the Ciudad Demo store) it
    stays reachable by TIENDA for demos, but TDF's menu does not offer it."""
    tenant = store_tenant()
    return tenant is not None and tenant.slug == slug


def _store_name(tenant):
    return str(getattr(tenant, "nombre", "") or "la tienda")[:60]


def _open(tenant, lead=""):
    body = (lead + "\n\n" if lead else "") + f"🛍️ Tienda de {_store_name(tenant)}. Tocá el botón para elegir."
    return body[:1024], (FLOW_MARKER,)


def _with_cart(order):
    return market.cart_text(order)


def answer(event, context, contact_key, clear, tenant=None):
    """(body, context, revision, buttons) for a store message, or None if it is not one.

    ``tenant`` is the organization whose store this is; by default the one the
    Conversa test number hosts. Any organization's own number passes its own."""
    tenant = tenant if tenant is not None else store_tenant()
    if tenant is None:
        return None
    command = None
    if event.content_type == "interactive":
        selection = event.selection if isinstance(event.selection, str) else ""
        command = _BUTTONS.get(selection)
    if event.content_type == "interactive" and command is None:
        if not selection.startswith("flow:"):
            return None
        try:
            chosen = json.loads(selection[len("flow:"):])
        except ValueError:
            return None
        if not isinstance(chosen, dict) or "producto" not in chosen:
            return None
        choice = market.parse_choice(chosen)
        if choice is None:
            body, buttons = _open(tenant, "No pude leer esa elección. Probá de nuevo.")
            return body, clear(context), None, buttons
        try:
            order = market.add_choice(tenant_id=tenant.id, pseudonym=contact_key,
                                      product_id=choice[0], quantity=choice[1])
        except market.MarketplaceChoiceError as error:
            lead = {
                "marketplace_stock_insufficient": "No hay stock suficiente para esa cantidad.",
                "marketplace_limit_reached": "Ya tenés el máximo permitido por persona de esa opción.",
            }.get(str(error), "Esa opción ya no está disponible.")
            body, buttons = _open(tenant, lead)
            return body, clear(context), None, buttons
        line = next((item for item in order.items if int(item.product_id or 0) == choice[0]), None)
        capped = line is not None and int(line.quantity or 0) < choice[1]
        note = "Es uno por persona, así que lo dejamos así.\n" if capped and int(line.quantity or 0) == 1 else (
            f"Hasta {int(line.quantity)} por persona, así que lo dejamos así.\n" if capped else "")
        body = ("✅ Agregado. " + note + "Tu pedido:\n" + _with_cart(order)
                + "\n\n¿Lo enviamos o seguís eligiendo? (También podés escribir LISTO o TIENDA.)")
        return body[:4096], clear(context), None, (menu(body, SEND, KEEP, SHOW),)
    if command is None:
        if event.content_type != "text":
            return None
        command = _plain(event.text)
    if command in _OPEN:
        body, buttons = _open(tenant)
        return body, clear(context), None, buttons
    if command in _FINISH:
        order = market.finish(tenant_id=tenant.id, pseudonym=contact_key)
        if order is None:
            body, buttons = _open(tenant, "Todavía no sumaste nada a tu pedido.")
            return body, clear(context), None, buttons
        from services import whatsapp_payments

        payment = whatsapp_payments.offer_payment(order, tenant)
        message = market.finished_message(order, _store_name(tenant), payment=payment)
        body = message["text"]
        if message["button"]:
            return body, clear(context), None, (link_button(message["button"]),)
        return body[:4096], clear(context), None, ()
    if command in _STATUS:
        order = market.latest_order(tenant.id, contact_key)
        if order is None:
            body, buttons = _open(tenant, "Todavía no tenés pedidos.")
            return body, clear(context), None, buttons
        if order.status == "draft":
            body = ("🛒 Tu pedido (sin enviar):\n" + _with_cart(order)
                    + "\n\n¿Lo enviamos? (También podés escribir LISTO, TIENDA o VACIAR.)")
            return body[:4096], clear(context), None, (menu(body, SEND, KEEP, EMPTY),)
        button = market.status_button(order)
        return market.status_text(order), clear(context), None, ((link_button(button),) if button else ())
    if command in _EMPTY:
        emptied = market.empty_draft(tenant_id=tenant.id, pseudonym=contact_key)
        body, buttons = _open(tenant, "Listo, vaciamos tu pedido." if emptied else "Tu pedido ya estaba vacío.")
        return body, clear(context), None, buttons
    return None
