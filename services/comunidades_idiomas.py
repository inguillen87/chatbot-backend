"""Portal del vecino in Portuguese and English: the labels the server writes, translated.

Only labels that the system itself writes are translated (types, categories, trades, levels,
badges, states). What people write (titles, comments, notices, claims) is shown as written.
Matching is exact, so a neighbour's own words are never touched.
"""
from __future__ import annotations

IDIOMAS = ("es", "pt", "en")
PAIS_A_IDIOMA = {"BR": "pt", "PT": "pt", "US": "en", "GB": "en", "CA": "en", "AU": "en", "IE": "en", "NZ": "en"}

# Spanish label → (Portuguese, English)
_ETIQUETAS = {
    # Marketplace
    "Vendo": ("Vendo", "Selling"), "Busco": ("Procuro", "Looking for"), "Regalo": ("Doo", "Giving away"),
    "Canjeo": ("Troco", "Swap"), "Presto": ("Empresto", "Lending"),
    "Perdí": ("Perdi", "Lost"), "Encontré": ("Achei", "Found"), "Llaves y documentos": ("Chaves e documentos", "Keys & documents"),
    "Hogar y muebles": ("Casa e móveis", "Home & furniture"), "Tecnología": ("Tecnologia", "Tech"),
    "Ropa y calzado": ("Roupas e calçados", "Clothes & shoes"), "Chicos": ("Crianças", "Kids"),
    "Deportes": ("Esportes", "Sports"), "Plantas y jardín": ("Plantas e jardim", "Plants & garden"),
    "Herramientas": ("Ferramentas", "Tools"), "Comida casera": ("Comida caseira", "Homemade food"),
    "Mascotas": ("Pets", "Pets"), "Otros": ("Outros", "Other"),
    "Solo mi comunidad": ("Só a minha comunidade", "Only my community"),
    "Todas las comunidades de mi administración": ("Todas as comunidades da minha administradora", "All communities of my property manager"),
    # Trades
    "Plomería": ("Encanador", "Plumbing"), "Electricidad": ("Eletricista", "Electrician"), "Gas": ("Gás", "Gas"),
    "Cerrajería": ("Chaveiro", "Locksmith"), "Pintura": ("Pintura", "Painting"), "Albañilería": ("Pedreiro", "Masonry"),
    "Aire acondicionado": ("Ar-condicionado", "Air conditioning"), "Carpintería": ("Marcenaria", "Carpentry"),
    "Jardinería": ("Jardinagem", "Gardening"), "Limpieza": ("Limpeza", "Cleaning"),
    "Fletes y mudanzas": ("Fretes e mudanças", "Moving"), "Técnico de electrodomésticos": ("Técnico de eletrodomésticos", "Appliance repair"),
    "Cuidado de personas": ("Cuidador", "Caregiving"), "Clases particulares": ("Aulas particulares", "Tutoring"),
    # Works
    "Planificada": ("Planejada", "Planned"), "En curso": ("Em andamento", "In progress"), "Terminada": ("Concluída", "Finished"),
    "Suspendida": ("Suspensa", "On hold"), "Antes": ("Antes", "Before"), "Durante": ("Durante", "During"),
    "Después": ("Depois", "After"), "Se cargó la obra.": ("Obra cadastrada.", "Work added."),
    # Levels and badges
    "Vecino nuevo": ("Vizinho novo", "New neighbour"), "Vecino presente": ("Vizinho presente", "Active neighbour"),
    "Vecino comprometido": ("Vizinho engajado", "Committed neighbour"), "Vecino ejemplar": ("Vizinho exemplar", "Model neighbour"),
    "Primer voto": ("Primeiro voto", "First vote"), "Votá en una decisión de la comunidad": ("Vote numa decisão da comunidade", "Vote on a community decision"),
    "Bien informado": ("Bem informado", "Well informed"), "Leé 5 avisos": ("Leia 5 avisos", "Read 5 notices"),
    "Ojo atento": ("Olho atento", "Sharp eye"), "Avisá un problema con el asistente": ("Avise um problema pelo assistente", "Report a problem to the assistant"),
    "Al día": ("Em dia", "Up to date"), "Tené la cuenta sin deuda": ("Fique sem dívidas", "Keep your account debt-free"),
    "Constante": ("Constante", "Consistent"), "Participá en 3 meses distintos": ("Participe em 3 meses diferentes", "Take part in 3 different months"),
    "Voz de la comunidad": ("Voz da comunidade", "Community voice"), "Votá en 3 decisiones": ("Vote em 3 decisões", "Vote on 3 decisions"),
    "Buen dato": ("Boa dica", "Great tip"), "Recomendá un oficio de confianza": ("Recomende um profissional de confiança", "Recommend a trusted tradesperson"),
    # Points
    "Votaste": ("Você votou", "You voted"), "Leíste un aviso": ("Você leu um aviso", "You read a notice"),
    "Avisaste un problema": ("Você avisou um problema", "You reported a problem"),
    "Informaste un pago": ("Você informou um pagamento", "You reported a payment"),
    "Recomendaste un oficio": ("Você recomendou um profissional", "You recommended a tradesperson"),
}
_PREFIJOS = ("Votaste", "Leíste un aviso", "Avisaste un problema", "Informaste un pago", "Recomendaste un oficio")


def idioma(pedido, pais: str | None = None) -> str:
    if isinstance(pedido, str) and pedido[:2].lower() in IDIOMAS:
        return pedido[:2].lower()
    return PAIS_A_IDIOMA.get(pais or "", "es")


def _texto(valor: str, i: int) -> str:
    if valor in _ETIQUETAS:
        return _ETIQUETAS[valor][i]
    for prefijo in _PREFIJOS:
        if valor.startswith(prefijo + ": "):
            return _ETIQUETAS[prefijo][i] + valor[len(prefijo):]
    return valor


# Where the system's own labels live; anything else (names, titles people wrote) is left alone.
_CLAVES = {"tipo_texto", "categoria_texto", "oficio_texto", "estado_texto", "momento_texto", "como", "texto"}
_POR_PADRE = {"nivel": {"nombre", "siguiente"}, "medallas": {"titulo"}}
_MAPAS = {"tipos", "categorias", "alcances"}


def traducir(datos, lengua: str, _padre: str | None = None):
    """The same structure with the system's own labels in ``lengua``; Spanish returns it untouched."""
    if lengua not in ("pt", "en"):
        return datos
    i = 0 if lengua == "pt" else 1
    if isinstance(datos, list):
        return [traducir(v, lengua, _padre) for v in datos]
    if not isinstance(datos, dict):
        return datos
    salida = {}
    for clave, valor in datos.items():
        if isinstance(valor, str) and (clave in _CLAVES or clave in _POR_PADRE.get(_padre or "", ()) or _padre in _MAPAS):
            salida[clave] = _texto(valor, i)
        else:
            salida[clave] = traducir(valor, lengua, clave if isinstance(valor, (dict, list)) else None)
    return salida


# --- The WhatsApp assistant in Portuguese and English ------------------------------------------
# The engine thinks in Spanish. For a community in Brazil or an English-speaking country, what the
# neighbour writes is put into Spanish first, and the answer (texts and button titles) back into
# their language. If translation is not available the conversation simply stays in Spanish.
_NOMBRES = {"pt": "Brazilian Portuguese", "en": "English"}
_ACCION = __import__("re").compile(r"^[a-z0-9_\-]{2,60}$")


def _llm(sistema: str, usuario: str) -> str | None:
    try:
        from services.llm_bridge import llamar_llm_para_generacion_texto
        return llamar_llm_para_generacion_texto(sistema, usuario, temperature=0.1, json_output=True)
    except Exception:
        return None


def a_castellano(texto: str, lengua: str) -> str:
    """A neighbour's message, in Spanish for the engine. Button ids and empty text pass through."""
    import json
    if lengua not in _NOMBRES or not isinstance(texto, str) or not texto.strip() or _ACCION.match(texto.strip()):
        return texto
    salida = _llm("Translate the user's message from " + _NOMBRES[lengua] + " to Rioplatense Spanish. Keep numbers, dates, "
                  'names and codes exactly. Answer only JSON: {"es": "..."}', json.dumps({"texto": texto[:1000]}, ensure_ascii=False))
    try:
        traducido = json.loads(salida or "")["es"]
        return traducido if isinstance(traducido, str) and traducido.strip() else texto
    except Exception:
        return texto


def mensajes_a(mensajes: list, lengua: str) -> list:
    """The assistant's answer (texts and button titles) in ``lengua``; on any failure, the Spanish original."""
    import json
    if lengua not in _NOMBRES or not mensajes:
        return mensajes
    carga = [{"texto": m.get("texto", ""), "botones": [b.get("titulo", "") for b in m.get("botones", [])]} for m in mensajes]
    salida = _llm("You translate WhatsApp messages of a residential community assistant from Spanish to " + _NOMBRES[lengua]
                  + ". Keep emojis, line breaks, amounts, dates, links, names of people and places, unit codes and anything in quotes "
                  "that a person wrote. Button titles must stay at most 20 characters. Return JSON with the same shape: "
                  '{"mensajes": [{"texto": "...", "botones": ["..."]}]}', json.dumps({"mensajes": carga}, ensure_ascii=False))
    try:
        traducidos = json.loads(salida or "")["mensajes"]
        if not isinstance(traducidos, list) or len(traducidos) != len(mensajes):
            return mensajes
        nuevos = []
        for original, t in zip(mensajes, traducidos):
            botones = original.get("botones", [])
            titulos = t.get("botones") if isinstance(t, dict) else None
            if not isinstance(t, dict) or not isinstance(t.get("texto"), str) or not isinstance(titulos, list) or len(titulos) != len(botones):
                return mensajes
            nuevos.append({**original, "texto": t["texto"],
                           "botones": [{**b, "titulo": (str(titulo).strip() or b.get("titulo", ""))[:20]} for b, titulo in zip(botones, titulos)]})
        return nuevos
    except Exception:
        return mensajes
