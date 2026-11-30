"""«Novedades y eventos» on Meta WhatsApp from the organization's published posts."""
from datetime import datetime, timedelta, timezone

from models import MunicipioPost, db
from tests.test_meta_whatsapp_claim_journey import Person, words
from tests.test_meta_whatsapp_crm_acceptance import crm_environment  # noqa: F401
from tests.test_meta_whatsapp_survey_journey import study  # noqa: F401


def _post(env, **fields):
    now = datetime.now(timezone.utc)
    post = MunicipioPost(municipio_id=env.owner.id, titulo=fields.pop("titulo"),
                         descripcion=fields.pop("descripcion", "Detalle de la publicación."),
                         fecha_publicacion=fields.pop("fecha_publicacion", now - timedelta(days=1)), **fields)
    db.session.add(post)
    db.session.commit()
    return post


def test_news_and_upcoming_events_are_listed_and_open_with_details(study):
    env = study.environment
    now = datetime.now(timezone.utc)
    event = _post(env, titulo="Festival de la Primavera", tipo_post="evento", ubicacion="Parque Municipal",
                  fecha_evento_inicio=now + timedelta(days=3), enlace="https://junin.example/festival",
                  imagen_url="https://cdn.example/flyer.jpg")
    _post(env, titulo="Nueva línea de colectivos", tipo_post="noticia")
    _post(env, titulo="Evento viejo", tipo_post="evento", fecha_evento_inicio=now - timedelta(days=10))
    _post(env, titulo="Programada", tipo_post="noticia", fecha_publicacion=now + timedelta(days=2))

    person = Person(env)
    listing = person.says("novedades")
    rows = listing[-1]["interactive"]["action"]["sections"][0]["rows"]
    titles = [r["title"] for r in rows]
    assert titles[0] == "Festival de la Primave…" or titles[0].startswith("Festival")
    assert any(t.startswith("Nueva línea") for t in titles)
    assert not any("viejo" in t or "Programada" in t for t in titles)

    detail = words(person.taps(f"news:{event.id}", "Festival"))
    assert "Parque Municipal" in detail and "https://junin.example/festival" in detail
    assert "https://cdn.example/flyer.jpg" in detail and "📅" in detail


def test_without_posts_the_published_orientation_still_answers(study):
    person = Person(study.environment)
    reply = person.says("novedades")
    assert reply, "never left without an answer"


def test_another_organizations_post_cannot_be_opened(study):
    env = study.environment
    foreign = MunicipioPost(municipio_id=env.owner.id + 999, titulo="Ajena", descripcion="x",
                            fecha_publicacion=datetime.now(timezone.utc) - timedelta(days=1))
    db.session.add(foreign)
    db.session.commit()
    reply = words(Person(env).taps(f"news:{foreign.id}", "Ajena"))
    assert "ya no está disponible" in reply and "Ajena" not in reply
