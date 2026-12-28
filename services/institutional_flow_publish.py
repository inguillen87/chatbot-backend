"""The «Encontrá tu trámite» WhatsApp form, published from the panel in one step.

Until now the form was pasted by hand into WhatsApp Manager. Here the server builds it from
the published knowledge, creates it in the organization's own WhatsApp account, publishes it,
checks that what Meta kept is byte for byte ours, and remembers it for that account, so the
menu starts using it. Publishing a form in Meta cannot be undone, so it only happens on an
explicit request, and nothing here ever shows a credential or a whole account number.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy.orm.attributes import flag_modified

from services.institutional_assistant_content import ContentError

KEY = "institutional_consult_flow"
UI = {
    "title": "Formulario de WhatsApp «Encontrá tu trámite»",
    "intro": "Un formulario dentro de WhatsApp para elegir ciudad y tema de una vez. Se arma con los temas publicados.",
    "asks_city": "Pregunta la ciudad", "asks_topic": "Pregunta el tema", "account": "Cuenta de WhatsApp terminada en {tail}",
    "state_published": "Publicado y al día", "state_outdated": "Publicado, pero los temas cambiaron: conviene publicarlo de nuevo",
    "state_failed": "El último intento no se completó", "state_none": "Todavía no se publicó en esta cuenta",
    "publish": "Publicar en WhatsApp", "publish_again": "Publicar la versión nueva",
    "confirm": "Publicar un formulario en Meta no se puede deshacer. ¿Publicarlo en esta cuenta?",
    "published_now": "Listo: el formulario quedó publicado y el menú de WhatsApp ya lo usa.",
    "no_accounts": "Esta organización todavía no tiene un número de WhatsApp conectado con su cuenta de Meta.",
    "blocked_permission": "Falta el permiso del servidor para administrar formularios en esa cuenta de Meta.",
    "blocked_not_published": "Primero publicá la base de conocimiento: el formulario se arma con sus temas.",
    "failed": "Meta no aceptó la publicación. No cambió nada en WhatsApp.", "failed_detail": "Meta respondió: {detail}",
    "loading": "Consultando…", "unavailable": "No se pudo consultar el estado del formulario.",
}


def _account_ref(waba: str) -> str:
    """How the panel names an account back to the server without carrying its number."""
    return hashlib.sha256(("consult-flow:" + waba).encode()).hexdigest()[:16]


def _accounts(tenant_id: int) -> list[str]:
    from models import ProviderSender
    seen: list[str] = []
    for sender in (ProviderSender.query.filter_by(tenant_id=tenant_id, channel="whatsapp")
                   .order_by(ProviderSender.updated_at.desc()).all()):
        waba = str(sender.waba_id or "").strip()
        if waba.isdigit() and waba not in seen:
            seen.append(waba)
    return seen


def _saved(tenant) -> dict:
    config = tenant.configuracion if isinstance(tenant.configuracion, dict) else {}
    value = config.get(KEY)
    return dict(value) if isinstance(value, dict) else {}


def _form(tenant, state):
    """The form as it would be published now: its Meta name, its document, its fingerprint and what it asks."""
    from services.institutional_assistant import workspace
    from services.institutional_consult_flow import build_consult_flow, consult_options, slug
    from services.meta_flow_json import canonical_flow_json
    published = workspace(tenant, state, public=True)
    knowledge = published.get("knowledge")
    if not isinstance(knowledge, dict):
        raise ContentError("knowledge_not_published", 409)
    organization = str(published["tenant"].get("name") or tenant.slug)
    try:
        document = json.loads(build_consult_flow(organization=organization, knowledge=knowledge).as_bytes())
    except ValueError:
        raise ContentError("knowledge_pack_without_topics", 409)
    fingerprint = hashlib.sha256(canonical_flow_json(document).encode("utf-8")).hexdigest()
    topics, localities = consult_options(knowledge)
    # A form's name is unique in its account: each content gets its own, so a new version never collides.
    name = ("consulta_" + (slug(organization) or "organizacion"))[:48] + "_" + fingerprint[:8]
    return name, document, fingerprint, topics, localities


def status(tenant, app_config, state) -> dict:
    """What the form asks today and, for each WhatsApp account of the organization, where it stands."""
    from services.meta_flow_management import resolve_meta_graph_credentials
    result = {"contract_version": "chatboc.institutional_flow_publication.v1",
              "tenant": {"id": tenant.id, "slug": tenant.slug}, "form": None, "accounts": [], "ui": dict(UI)}
    if state is None or state.get("visibility") != "public":
        result["blocked"] = "not_published"
        return result
    _, _, fingerprint, topics, localities = _form(tenant, state)
    result["form"] = {"cities": [item["title"] for item in localities], "topics": [item["title"] for item in topics]}
    saved = _saved(tenant)
    for waba in _accounts(tenant.id):
        entry = saved.get(waba) if isinstance(saved.get(waba), dict) else {}
        credentials = resolve_meta_graph_credentials(waba_id=waba, app_config=app_config)
        if entry.get("publicado") is True:
            where = "published" if entry.get("huella") == fingerprint else "outdated"
        else:
            where = "failed" if entry.get("problema") else "none"
        result["accounts"].append({"ref": _account_ref(waba), "tail": waba[-4:], "state": where,
            "published_at": entry.get("at") if entry.get("publicado") is True else None,
            "can_publish": bool(credentials.ready and credentials.access_token) and where != "published",
            "blocked": None if credentials.ready and credentials.access_token else "permission",
            "problem": str(entry.get("problema"))[:300] if where == "failed" and entry.get("problema") else None})
    if not result["accounts"]:
        result["blocked"] = "no_accounts"
    return result


def publish(session, tenant, app_config, state, account_ref) -> dict:
    """Create, upload and publish the form in one account, verify it, and start using it there."""
    from services.meta_flow_management import MetaFlowGraphClient, MetaFlowManagementError, resolve_meta_graph_credentials
    if state is None or state.get("visibility") != "public":
        raise ContentError("knowledge_not_published", 409)
    waba = next((item for item in _accounts(tenant.id) if _account_ref(item) == account_ref), None)
    if waba is None:
        raise ContentError("consult_flow_account_unknown", 404)
    credentials = resolve_meta_graph_credentials(waba_id=waba, app_config=app_config)
    if not credentials.ready or not credentials.access_token:
        raise ContentError("consult_flow_permission_missing", 409)
    name, document, fingerprint, _, _ = _form(tenant, state)
    saved = _saved(tenant)
    entry = saved.get(waba) if isinstance(saved.get(waba), dict) else {}
    # A form already created for this exact content (published, or left half-way) is reused, never duplicated.
    known = str(entry.get("flow_id") or "") if entry.get("huella") == fingerprint else ""
    # The form the menu uses today stays in use until the new one is really published.
    serving = ({"sirve": entry.get("flow_id") if entry.get("publicado") is True else entry.get("sirve")}
               if (entry.get("publicado") is True and entry.get("flow_id")) or entry.get("sirve") else {})

    def keep(flow_id: str, published: bool, problem: str | None = None):
        saved[waba] = {"flow_id": flow_id, "huella": fingerprint, "publicado": published,
                       "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       **({} if published else serving), **({"problema": problem[:300]} if problem else {})}
        config = dict(tenant.configuracion) if isinstance(tenant.configuracion, dict) else {}
        config[KEY] = saved
        tenant.configuracion = config
        flag_modified(tenant, "configuracion")
        session.flush()

    try:
        done = MetaFlowGraphClient(credentials).provision_and_publish(
            flow_name=name, category="OTHER", document=document, expected_sha256=fingerprint,
            endpoint_uri=None, meta_flow_id=known or None, publish=True)
    except MetaFlowManagementError as error:
        details = error.details if isinstance(error.details, dict) else {}
        created = str(details.get("meta_flow_id") or "")
        errors = details.get("validation_errors")
        detail = "; ".join(str(item.get("message") or item.get("error") or item)[:160]
                           for item in errors[:5] if isinstance(item, dict)) if isinstance(errors, list) else ""
        if created.isdigit():
            keep(created, False, detail or error.code)
            session.commit()  # the next attempt continues this draft instead of creating another
        raise ContentError("consult_flow_meta_refused", 502) from error
    flow_id = str(done["verification"].get("meta_flow_id") or known or "")
    if not flow_id.isdigit():
        raise ContentError("consult_flow_meta_refused", 502)
    keep(flow_id, True)
    session.commit()
    return {"published": True, "created": bool(done.get("created")), "published_now": bool(done.get("published_now"))}


def published_flow_id(tenant, waba) -> str:
    """The form to open from the menu for the account a number belongs to, if the panel published one."""
    entry = _saved(tenant).get(str(waba or "").strip()) if tenant is not None else None
    if not isinstance(entry, dict):
        return ""
    flow_id = str(entry.get("flow_id") if entry.get("publicado") is True else entry.get("sirve") or "")
    return flow_id if flow_id.isdigit() and 6 <= len(flow_id) <= 32 else ""
