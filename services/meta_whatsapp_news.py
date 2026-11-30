"""«Novedades y eventos» on Meta WhatsApp, from the organization's own published posts.

Press or the organization's team publish news and events (title, date, place,
flyer, link) in the admin panel; people see them here without visiting any
site. Works the same for a government (noticias, agenda) and a company
(novedades, promociones). Only published posts of this organization are shown.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta, timezone

from models import MunicipioPost
from services.meta_whatsapp_outbox import MetaReplyContent, _reply_messages

NEWS_MENU_ID = "menu:novedades"
_ASKS = re.compile(r"^(?:ver\s+)?(?:las\s+)?(?:novedades|noticias|eventos|agenda|actividades|que\s+hay(?:\s+de\s+nuevo)?|"
                   r"que\s+eventos\s+hay|agenda\s+cultural|promociones)[\s?!.]*$")
_TOPIC = re.compile(r"novedad|noticia|evento|agenda")
_TYPES = ("noticia", "evento", "informacion", "promocion")
_DAYS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")


def _fold(text) -> str:
    text = unicodedata.normalize("NFKD", str(text or "").lower())
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


def _short(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _aware(value):
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _when(post) -> str:
    start = _aware(post.fecha_evento_inicio)
    if start:
        local = start.astimezone(timezone(timedelta(hours=-3)))
        hour = f" · {local:%H:%M} h" if (local.hour, local.minute) != (0, 0) else ""
        return f"📅 {_DAYS[local.weekday()].capitalize()} {local.day}/{local.month}{hour}"
    published = _aware(post.fecha_publicacion)
    return f"📰 {published.day}/{published.month}" if published else "📰"


def wants_news(text_or_selection) -> bool:
    if not isinstance(text_or_selection, str):
        return False
    if text_or_selection == NEWS_MENU_ID or text_or_selection.startswith("news:"):
        return True
    if text_or_selection.startswith("knowledge:"):
        return bool(_TOPIC.search(_fold(text_or_selection)))
    return bool(_ASKS.match(_fold(text_or_selection).strip("¿?")))


def _posts(owner_id, now):
    rows = (MunicipioPost.query.filter(MunicipioPost.municipio_id == owner_id,
                                       MunicipioPost.tipo_post.in_(_TYPES))
            .order_by(MunicipioPost.fecha_publicacion.desc()).limit(60).all())
    upcoming, recent = [], []
    for post in rows:
        published = _aware(post.fecha_publicacion)
        if published and published > now:
            continue  # scheduled for later
        start, end = _aware(post.fecha_evento_inicio), _aware(post.fecha_evento_fin)
        if start:
            if (end or start) >= now - timedelta(hours=6):
                upcoming.append(post)
        elif published and published >= now - timedelta(days=60):
            recent.append(post)
    upcoming.sort(key=lambda p: _aware(p.fecha_evento_inicio))
    return (upcoming + recent)[:10]


def _detail(post) -> str:
    parts = [f"*{_short(post.titulo, 200)}*"]
    if post.subtitulo:
        parts.append(_short(post.subtitulo, 200))
    meta = [_when(post)]
    if post.ubicacion:
        meta.append(f"📍 {_short(post.ubicacion, 160)}")
    parts.append("\n".join(meta))
    parts.append(_short(post.descripcion, 900))
    if isinstance(post.imagen_url, str) and post.imagen_url.startswith("https://"):
        parts.append(f"🖼️ Flyer: {post.imagen_url}")
    if isinstance(post.enlace, str) and post.enlace.startswith(("https://", "http://")):
        parts.append(f"🔗 Más información: {post.enlace}")
    return "\n\n".join(parts)


def try_execute_meta_news(turn, sink, text_or_selection, *, now=None) -> bool:
    """False when the request is not about news or the organization has none published."""
    if not wants_news(text_or_selection):
        return False
    now = now or datetime.now(timezone.utc)
    owner_id = turn.owner_user.id
    recipient = sink.unit.contact_identity[1:]
    if text_or_selection.startswith("news:"):
        post_id = text_or_selection.split(":", 1)[1]
        post = (MunicipioPost.query.filter_by(id=int(post_id), municipio_id=owner_id).one_or_none()
                if post_id.isdigit() else None)
        if post is None or post.tipo_post not in _TYPES:
            sink.emit_text("Esa publicación ya no está disponible. Escribí NOVEDADES para ver las actuales.")
            return True
        body = _detail(post)
        item = MetaReplyContent("interactive_buttons", _short(body, 1024),
                                rows=({"id": NEWS_MENU_ID, "title": "📰 Más novedades"},))
        try:
            _reply_messages(item, recipient)
        except Exception:
            sink.emit_text(body[:4096] + "\n\nEscribí NOVEDADES para ver más o MENÚ para volver.")
            return True
        if len(body) > 1024:
            sink.emit_text(body[:4096])
            sink.emit_text("Escribí NOVEDADES para ver más o MENÚ para volver.")
        else:
            sink._extend((item,))
        return True
    posts = _posts(owner_id, now)
    if not posts:
        return False
    rows = tuple({"id": f"news:{post.id}", "title": _short(post.titulo, 24),
                  "description": _short(f"{_when(post)} · {post.titulo}", 72)} for post in posts)
    item = MetaReplyContent("interactive_list", "📰 *Novedades y eventos*\n\nElegí una para ver el detalle, "
                            "con fecha, lugar y enlaces.", rows=rows)
    try:
        _reply_messages(item, recipient)
    except Exception:
        lines = "\n".join(f"• {post.titulo} ({_when(post)})" for post in posts)
        sink.emit_text("📰 Novedades y eventos\n\n" + lines + "\n\nEscribí MENÚ para volver.")
        return True
    sink._extend((item,))
    return True
