"""Survey inference: weighting, margins of error, data quality and the technical sheet.

What a serious pollster publishes next to every number:

* **Weighting (raking).** The sample is adjusted to known population shares
  (sex, age range, neighbourhood, province, or the answers to a profile
  question) by iterative proportional fitting, with weights trimmed so no one
  counts more than ``MAX_WEIGHT_RATIO`` times the average.
* **Effective sample and design effect.** Weighting costs precision; Kish's
  effective n says how much (n_eff = (Σw)² / Σw²).
* **Margin of error.** 95 % by default, with the finite population correction
  when the universe is known. For each option: the share and its interval
  (Wilson when unweighted; normal approximation on n_eff when weighted).
* **Data quality.** Responses that look careless or produced in bulk are
  flagged, never silently deleted: straight-lining (the same position on every
  closed question), open answers copied across many responses, and bursts of
  identical answers within minutes.
* **Technical sheet.** Universe, sample, method, dates, weighting and margin,
  ready to publish with the results.

Pure functions over plain data; the analytics service feeds them a response
snapshot. Nothing here reads personal data beyond the profile fields used for
weighting, and nothing leaves the organization's own survey.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable, Mapping, Sequence

Z = {0.90: 1.6449, 0.95: 1.96, 0.99: 2.5758}
MAX_WEIGHT_RATIO = 5.0
RAKING_MAX_ITERATIONS = 100
RAKING_TOLERANCE = 1e-6
PROFILE_FIELDS = ("genero", "rango_etario", "barrio", "ciudad", "provincia")
STRAIGHT_LINE_MIN_QUESTIONS = 4
COPIED_TEXT_MIN_REPEATS = 3
BURST_WINDOW_SECONDS = 300
BURST_MIN_RESPONSES = 5
# With one or two questions many honest people answer the same: only longer identical patterns
# arriving together look like one person (or a script) voting many times.
BURST_MIN_QUESTIONS = 3


@dataclass(frozen=True)
class Respondent:
    """One response reduced to what inference needs."""
    id: int
    profile: Mapping[str, str]                     # field or "q:<id>" → category
    answers: Mapping[int, frozenset[int]]           # closed question id → option ids
    positions: Mapping[int, int] = field(default_factory=dict)  # single-choice qid → option position
    texts: Mapping[int, str] = field(default_factory=dict)      # open question id → text
    submitted_at: datetime | None = None


# How people write a category in the population table vs how the form stored it.
SYNONYMS = {"mujer": "femenino", "mujeres": "femenino", "f": "femenino", "female": "femenino",
            "varon": "masculino", "varones": "masculino", "hombre": "masculino", "hombres": "masculino",
            "m": "masculino", "male": "masculino", "no binario": "no_binario", "no binarie": "no_binario"}


def _norm(value: Any) -> str:
    text = unicodedata.normalize("NFD", str(value or "")).encode("ascii", "ignore").decode()
    text = " ".join(text.casefold().split())
    return SYNONYMS.get(text, text)


# ---------------------------------------------------------------- weighting


def rake(respondents: Sequence[Respondent], variables: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Iterative proportional fitting to the target shares of each variable.

    ``variables``: [{"field": "genero", "targets": {"Mujer": 0.52, "Varón": 0.48}}, ...]
    Categories are compared case- and accent-insensitively. A respondent with
    no value for a variable keeps its weight for that variable (it is reported).
    Returns weights by respondent id plus diagnostics.
    """
    weights = {r.id: 1.0 for r in respondents}
    if not respondents or not variables:
        return {"weights": weights, "converged": True, "iterations": 0, "variables": [], "trimmed": 0}
    prepared = []
    for variable in variables:
        name = str(variable.get("field") or "")
        raw = variable.get("targets") or {}
        total = sum(float(v) for v in raw.values() if _positive(v))
        if not name or total <= 0:
            continue
        targets = {_norm(k): float(v) / total for k, v in raw.items() if _positive(v)}
        labels = {_norm(k): str(k) for k in raw}
        prepared.append((name, targets, labels))

    def value(respondent: Respondent, name: str) -> str | None:
        found = respondent.profile.get(name)
        return _norm(found) if found not in (None, "") else None

    converged, iteration = False, 0
    for iteration in range(1, RAKING_MAX_ITERATIONS + 1):
        largest_change = 0.0
        for name, targets, _ in prepared:
            covered = [r for r in respondents if value(r, name) in targets]
            mass = sum(weights[r.id] for r in covered)
            if mass <= 0:
                continue
            current = defaultdict(float)
            for r in covered:
                current[value(r, name)] += weights[r.id]
            for r in covered:
                category = value(r, name)
                if current[category] > 0:
                    factor = targets[category] * mass / current[category]
                    largest_change = max(largest_change, abs(factor - 1.0))
                    weights[r.id] *= factor
        if largest_change < RAKING_TOLERANCE:
            converged = True
            break

    # Trim and rescale until stable: rescaling after a cap can push another weight over it.
    trimmed = 0
    for _ in range(50):
        mean = sum(weights.values()) / len(weights)
        weights = {k: v / mean for k, v in weights.items()}  # average weight 1
        capped = _trim(weights)
        trimmed = max(trimmed, capped)
        if capped == 0:
            break
    mean = sum(weights.values()) / len(weights)
    weights = {k: v / mean for k, v in weights.items()}

    report = []
    for name, targets, labels in prepared:
        observed = Counter(value(r, name) for r in respondents)
        weighted = defaultdict(float)
        for r in respondents:
            weighted[value(r, name)] += weights[r.id]
        n = len(respondents)
        missing = observed.get(None, 0)
        covered_weight = sum(v for k, v in weighted.items() if k in targets) or 1.0
        report.append({
            "field": name,
            "missing": missing,
            "categories": [{
                "category": labels[key],
                "target": round(share, 4),
                "sample": round(observed.get(key, 0) / max(n - missing, 1), 4),
                "weighted": round(weighted.get(key, 0.0) / covered_weight, 4),
                "count": observed.get(key, 0),
            } for key, share in targets.items()],
            "empty_categories": [labels[key] for key in targets if observed.get(key, 0) == 0],
        })
    return {"weights": weights, "converged": converged, "iterations": iteration, "variables": report,
            "trimmed": trimmed}


def _positive(value: Any) -> bool:
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


def _trim(weights: dict[int, float]) -> int:
    """Cap weights at MAX_WEIGHT_RATIO × mean (and floor at its inverse); returns how many were capped."""
    if not weights:
        return 0
    mean = sum(weights.values()) / len(weights)
    upper, lower = mean * MAX_WEIGHT_RATIO, mean / MAX_WEIGHT_RATIO
    capped = 0
    for key, w in weights.items():
        if w > upper:
            weights[key], capped = upper, capped + 1
        elif w < lower:
            weights[key], capped = lower, capped + 1
    return capped


def effective_n(weights: Iterable[float]) -> float:
    values = [w for w in weights if w > 0]
    if not values:
        return 0.0
    return sum(values) ** 2 / sum(w * w for w in values)


# ---------------------------------------------------------------- margins


def margin_of_error(p: float, n: float, *, confidence: float = 0.95, universe: int | None = None) -> float:
    """Half-width of the interval for a proportion, with finite population correction."""
    if n <= 0:
        return 1.0
    z = Z.get(confidence, 1.96)
    moe = z * math.sqrt(max(p * (1 - p), 0.0) / n)
    if universe and universe > n:
        moe *= math.sqrt((universe - n) / (universe - 1))
    return moe


def wilson(successes: float, n: float, *, confidence: float = 0.95) -> tuple[float, float]:
    if n <= 0:
        return 0.0, 1.0
    z = Z.get(confidence, 1.96)
    p = successes / n
    denominator = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return max(0.0, centre - half), min(1.0, centre + half)


def estimates(respondents: Sequence[Respondent], weights: Mapping[int, float], question_id: int,
              option_ids: Sequence[int], *, confidence: float = 0.95, universe: int | None = None,
              weighted: bool, intervals: bool = True) -> dict[str, Any]:
    """Share of respondents choosing each option among those who answered the question."""
    answered = [r for r in respondents if r.answers.get(question_id)]
    n = len(answered)
    w = {r.id: (weights.get(r.id, 1.0) if weighted else 1.0) for r in answered}
    total = sum(w.values())
    n_eff = effective_n(w.values()) if weighted else float(n)
    rows = []
    for option_id in option_ids:
        chosen = [r for r in answered if option_id in r.answers[question_id]]
        share = (sum(w[r.id] for r in chosen) / total) if total else 0.0
        if weighted:
            moe = margin_of_error(share, n_eff, confidence=confidence, universe=universe)
            low, high = max(0.0, share - moe), min(1.0, share + moe)
        else:
            low, high = wilson(len(chosen), n, confidence=confidence)
            if universe and universe > n and n:
                # Narrow the Wilson interval by the same finite population factor.
                fpc = math.sqrt((universe - n) / (universe - 1))
                low, high = share - (share - low) * fpc, share + (high - share) * fpc
        rows.append({"option_id": option_id, "count": len(chosen), "share": round(share, 4),
                     "raw_share": round(len(chosen) / n, 4) if n else 0.0,
                     "low": round(low, 4) if intervals else None, "high": round(high, 4) if intervals else None})
    return {"question_id": question_id, "answered": n, "effective_n": round(n_eff, 1), "options": rows,
            "leader_is_clear": _leader_is_clear(rows) if intervals else None}


def _leader_is_clear(rows: Sequence[Mapping[str, Any]]) -> bool | None:
    """Whether the top option's interval stays above the runner-up's (a «technical tie» otherwise)."""
    ordered = sorted(rows, key=lambda row: row["share"], reverse=True)
    if len(ordered) < 2 or ordered[0]["share"] == 0:
        return None
    return ordered[0]["low"] > ordered[1]["high"]


# ---------------------------------------------------------------- quality


def quality(respondents: Sequence[Respondent]) -> dict[str, Any]:
    """Flags per respondent with the reason; nothing is excluded unless the organization decides."""
    flags: dict[int, list[str]] = defaultdict(list)

    for r in respondents:
        positions = list(r.positions.values())
        if len(positions) >= STRAIGHT_LINE_MIN_QUESTIONS and len(set(positions)) == 1:
            flags[r.id].append("straight_lining")

    texts = defaultdict(list)
    for r in respondents:
        for text in r.texts.values():
            key = re.sub(r"\W+", " ", _norm(text)).strip()
            if len(key) >= 12:
                texts[key].append(r.id)
    for ids in texts.values():
        if len(set(ids)) >= COPIED_TEXT_MIN_REPEATS:
            for rid in set(ids):
                flags[rid].append("copied_open_answer")

    signature = defaultdict(list)
    for r in respondents:
        if r.submitted_at is None or len(r.answers) < BURST_MIN_QUESTIONS:
            continue
        key = tuple(sorted((q, tuple(sorted(o))) for q, o in r.answers.items()))
        signature[key].append(r)
    for group in signature.values():
        group.sort(key=lambda r: r.submitted_at)
        start = 0
        for end in range(len(group)):
            while (group[end].submitted_at - group[start].submitted_at).total_seconds() > BURST_WINDOW_SECONDS:
                start += 1
            if end - start + 1 >= BURST_MIN_RESPONSES:
                for r in group[start:end + 1]:
                    if "identical_burst" not in flags[r.id]:
                        flags[r.id].append("identical_burst")

    counts = Counter(reason for reasons in flags.values() for reason in reasons)
    n = len(respondents)
    flagged = len(flags)
    return {
        "responses": n,
        "flagged": flagged,
        "flagged_share": round(flagged / n, 4) if n else 0.0,
        "reasons": dict(counts),
        "flagged_ids": sorted(flags),
        "score": round(1 - flagged / n, 4) if n else None,
    }


# ---------------------------------------------------------------- technical sheet


DESIGNS = {
    "probability": "Muestra probabilística declarada",
    "nonprobability": "Participación abierta (muestra no probabilística)",
    "census": "Relevamiento censal declarado",
    "unknown": "Diseño muestral no documentado",
}


def technical_sheet(*, title: str, organization: str, universe_label: str | None, universe: int | None,
                    n: int, n_eff: float, channels: Mapping[str, int], first: datetime | None,
                    last: datetime | None, weighting: Sequence[str], confidence: float,
                    excluded: int, design: str = "unknown") -> dict[str, Any]:
    """The sheet published with the results. A margin of error appears only for a declared
    probability sample: for open participation it would be misleading (AAPOR's guidance)."""
    moe = (margin_of_error(0.5, n_eff, confidence=confidence, universe=universe)
           if design == "probability" and n_eff else None)
    method = ", ".join(f"{_channel_label(k)} ({v})" for k, v in sorted(channels.items(), key=lambda i: -i[1]))
    lines = [
        ("Encuesta", title),
        ("Realizada por", organization),
        ("Universo", universe_label or "Personas que respondieron por los canales de la organización"),
        ("Tamaño del universo", f"{universe:,}".replace(",", ".") if universe else "No informado"),
        ("Muestra", f"{n} respuestas válidas" + (f" ({excluded} excluidas por calidad)" if excluded else "")),
        ("Método", f"Autoadministrada por {method}" if method else "Autoadministrada"),
        ("Fechas", _dates(first, last)),
        ("Ponderación", "Por " + ", ".join(weighting) if weighting else "Sin ponderar"),
        ("Diseño", DESIGNS.get(design, DESIGNS["unknown"])),
        ("Margen de error", f"±{moe * 100:.1f} % con {int(confidence * 100)} % de confianza (máximo, p = 50 %)"
                            if moe is not None else "Sin error muestral (relevamiento censal)" if design == "census"
                            else "No corresponde: la muestra no es probabilística" if design == "nonprobability"
                            else "Sin calcular: falta declarar el diseño muestral"),
    ]
    note = {
        "probability": "El margen supone el diseño probabilístico declarado por el responsable en la ficha metodológica.",
        "census": "Relevamiento censal declarado: los resultados no tienen error de muestreo, sí pueden tener otros errores.",
    }.get(design, "Los resultados describen a quienes respondieron. Para publicar un margen de error, declará un "
                  "diseño probabilístico en la ficha metodológica.")
    return {"lines": [{"label": k, "value": v} for k, v in lines], "note": note,
            "margin_of_error": round(moe, 4) if moe is not None else None}


def _channel_label(channel: str) -> str:
    return {"whatsapp": "WhatsApp", "web": "web", "qr": "QR", "widget": "chat web", "sin_canal": "otros"}.get(
        channel, channel)


def _dates(first: datetime | None, last: datetime | None) -> str:
    if first is None or last is None:
        return "Sin respuestas"
    if first.date() == last.date():
        return first.strftime("%d/%m/%Y")
    return f"Del {first.strftime('%d/%m/%Y')} al {last.strftime('%d/%m/%Y')}"


# ---------------------------------------------------------------- survey adapter

CONFIG_KEY = "survey_inference"
CLOSED_TYPES = {"opcion_unica", "opcion_multiple", "rating_emoji"}
QUALITY_REASON_LABELS = {
    "straight_lining": "Misma posición en todas las preguntas cerradas",
    "copied_open_answer": "Respuesta abierta copiada en varias respuestas",
    "identical_burst": "Respuestas idénticas en pocos minutos",
}
FIELD_LABELS = {"genero": "sexo", "rango_etario": "edad", "barrio": "barrio", "ciudad": "ciudad",
                "provincia": "provincia"}


def survey_config(tenant: Any, encuesta_id: int) -> dict[str, Any]:
    cfg = getattr(tenant, "configuracion", None)
    store = cfg.get(CONFIG_KEY) if isinstance(cfg, dict) else None
    raw = store.get(str(int(encuesta_id))) if isinstance(store, dict) else None
    return dict(raw) if isinstance(raw, dict) else {}


def clean_config(raw: Mapping[str, Any], question_ids: set[int]) -> dict[str, Any]:
    """Validate what the organization sets: universe, confidence, weighting variables, exclusions."""
    if not isinstance(raw, Mapping):
        raise ValueError("inference_config_invalid")
    universe = raw.get("universe")
    if universe in ("", None):
        universe = None
    elif not isinstance(universe, int) or isinstance(universe, bool) or not 1 <= universe <= 2_000_000_000:
        raise ValueError("inference_universe_invalid")
    confidence = raw.get("confidence", 0.95)
    if confidence not in Z:
        raise ValueError("inference_confidence_invalid")
    variables = []
    for item in raw.get("variables") or []:
        if not isinstance(item, Mapping):
            raise ValueError("inference_variable_invalid")
        name = str(item.get("field") or "")
        if name not in PROFILE_FIELDS and not (name.startswith("q:") and name[2:].isdigit()
                                                 and int(name[2:]) in question_ids):
            raise ValueError("inference_variable_invalid")
        targets = item.get("targets")
        if not isinstance(targets, Mapping) or not 2 <= len(targets) <= 40 or not all(
                isinstance(k, str) and 0 < len(k) <= 120 and _positive(v) for k, v in targets.items()):
            raise ValueError("inference_targets_invalid")
        variables.append({"field": name, "label": str(item.get("label") or FIELD_LABELS.get(name, name))[:60],
                          "targets": {k: float(v) for k, v in targets.items()}})
    if len(variables) > 5:
        raise ValueError("inference_too_many_variables")
    return {
        "universe": universe,
        "universe_label": str(raw.get("universe_label") or "")[:160] or None,
        "confidence": confidence,
        "variables": variables,
        "exclude_flagged": raw.get("exclude_flagged") is True,
    }


def save_config(tenant: Any, encuesta_id: int, config: dict[str, Any]) -> None:
    from models import db

    cfg = dict(getattr(tenant, "configuracion", None) or {})
    store = dict(cfg.get(CONFIG_KEY) or {})
    store[str(int(encuesta_id))] = config
    cfg[CONFIG_KEY] = store
    tenant.configuracion = cfg
    db.session.add(tenant)
    db.session.commit()


def _respondents(encuesta: Any, responses: Sequence[Any]) -> list[Respondent]:
    questions = {q.id: q for q in encuesta.preguntas}
    option_text = {o.id: o.texto for q in encuesta.preguntas for o in q.opciones}
    position = {o.id: index for q in encuesta.preguntas
                for index, o in enumerate(sorted(q.opciones, key=lambda o: o.orden))}
    people = []
    for response in responses:
        answers: dict[int, set[int]] = defaultdict(set)
        texts: dict[int, str] = {}
        for detail in response.detalles:
            question = questions.get(detail.pregunta_id)
            if question is None:
                continue
            if detail.opcion_id and question.tipo in CLOSED_TYPES and detail.opcion_id in option_text:
                answers[question.id].add(detail.opcion_id)
            if detail.texto_libre and question.tipo == "abierta":
                texts[question.id] = str(detail.texto_libre)
        profile = {name: getattr(response, name) for name in PROFILE_FIELDS if getattr(response, name, None)}
        positions = {}
        for qid, chosen in answers.items():
            if questions[qid].tipo == "opcion_unica" and len(chosen) == 1:
                only = next(iter(chosen))
                profile[f"q:{qid}"] = option_text[only]
                positions[qid] = position[only]
        people.append(Respondent(id=response.id, profile=profile,
                                 answers={q: frozenset(o) for q, o in answers.items()},
                                 positions=positions, texts=texts, submitted_at=response.submitted_at))
    return people


COMPOSITION_FIELDS = ("genero", "rango_etario", "barrio")
COMPOSITION_LABELS = {"femenino": "Mujeres", "masculino": "Varones", "no_binario": "No binarie"}


def composition(sample: Sequence[Respondent], *, top: int = 10) -> dict[str, list[dict[str, Any]]]:
    """Who answered, by sex, age and neighbourhood: what a population table is compared against."""
    result: dict[str, list[dict[str, Any]]] = {}
    for field in COMPOSITION_FIELDS:
        counts = Counter(_norm(r.profile.get(field)) for r in sample if r.profile.get(field) not in (None, ""))
        known = sum(counts.values())
        if not known:
            continue
        result[field] = [{"category": COMPOSITION_LABELS.get(key, key.capitalize() if field == "genero" else key),
                          "key": key, "count": count, "share": round(count / known, 4)}
                         for key, count in counts.most_common(top)]
    return result


CROSSTAB_FIELDS = ("genero", "rango_etario")
CROSSTAB_MIN_GROUP = 5  # Smaller groups are listed as too few to read, never as a percentage.


def crosstabs(sample: Sequence[Respondent], weights: Mapping[int, float], question_id: int,
              option_ids: Sequence[int], labels: Mapping[int, str], *, weighted: bool) -> dict[str, list]:
    """How each group answered one question (sex, age): what a decision maker reads first."""
    tables: dict[str, list] = {}
    for field in CROSSTAB_FIELDS:
        groups: dict[str, list[Respondent]] = defaultdict(list)
        for r in sample:
            value = r.profile.get(field)
            if value not in (None, "") and r.answers.get(question_id):
                groups[_norm(value)].append(r)
        rows = []
        for key, members in sorted(groups.items(), key=lambda item: -len(item[1])):
            label = COMPOSITION_LABELS.get(key, key.capitalize() if field == "genero" else key)
            if len(members) < CROSSTAB_MIN_GROUP:
                rows.append({"category": label, "n": len(members), "too_few": True, "options": []})
                continue
            w = {r.id: (weights.get(r.id, 1.0) if weighted else 1.0) for r in members}
            total = sum(w.values()) or 1.0
            rows.append({"category": label, "n": len(members), "too_few": False, "options": [
                {"option_id": option_id, "label": labels.get(option_id),
                 "share": round(sum(w[r.id] for r in members if option_id in r.answers[question_id]) / total, 4)}
                for option_id in option_ids]})
        if rows:
            tables[field] = rows
    return tables


def build_inference(encuesta: Any, responses: Sequence[Any], config: Mapping[str, Any], *,
                    organization: str = "", design: str = "unknown") -> dict[str, Any]:
    """Weighted results with intervals, quality and the technical sheet for one survey."""
    everyone = _respondents(encuesta, responses)
    checked = quality(everyone)
    flagged = set(checked["flagged_ids"])
    excluded = len(flagged) if config.get("exclude_flagged") else 0
    sample = [r for r in everyone if not (config.get("exclude_flagged") and r.id in flagged)]
    variables = list(config.get("variables") or [])
    raked = rake(sample, variables)
    weights = raked["weights"]
    weighted = bool(variables)
    confidence = config.get("confidence", 0.95)
    universe = config.get("universe")
    n_eff = effective_n(weights.values()) if weighted else float(len(sample))
    results = []
    for question in sorted(encuesta.preguntas, key=lambda q: q.orden):
        if question.tipo not in CLOSED_TYPES:
            continue
        options = sorted(question.opciones, key=lambda o: o.orden)
        estimate = estimates(sample, weights, question.id, [o.id for o in options], confidence=confidence,
                             universe=universe, weighted=weighted, intervals=design == "probability")
        labels = {o.id: o.texto for o in options}
        estimate["question"] = question.texto
        estimate["type"] = question.tipo
        for row in estimate["options"]:
            row["label"] = labels.get(row["option_id"])
        if len(results) < 6:
            estimate["crosstabs"] = crosstabs(sample, weights, question.id, [o.id for o in options], labels,
                                              weighted=weighted)
        results.append(estimate)
    channels = Counter(getattr(r, "canal", None) or "sin_canal" for r in responses
                       if not (config.get("exclude_flagged") and r.id in flagged))
    dates = [r.submitted_at for r in responses if r.submitted_at is not None]
    sheet = technical_sheet(
        title=encuesta.titulo, organization=organization or "La organización",
        universe_label=config.get("universe_label"), universe=universe, n=len(sample), n_eff=n_eff,
        channels=channels, first=min(dates) if dates else None, last=max(dates) if dates else None,
        weighting=[v.get("label") or FIELD_LABELS.get(v["field"], v["field"]) for v in variables],
        confidence=confidence, excluded=excluded, design=design)
    return {
        "composition": composition(sample),
        "design": design,
        "inference_authorized": design == "probability",
        "contract_version": "surveys.inference.v1",
        "sample": {"responses": len(everyone), "used": len(sample), "excluded": excluded,
                   "effective_n": round(n_eff, 1),
                   "design_effect": round(len(sample) / n_eff, 2) if n_eff else None,
                   "margin_of_error": sheet["margin_of_error"], "confidence": confidence},
        "weighting": {"applied": weighted, "converged": raked["converged"], "trimmed": raked["trimmed"],
                      "variables": raked["variables"]},
        "quality": {**{k: v for k, v in checked.items() if k != "flagged_ids"},
                    "reason_labels": {k: QUALITY_REASON_LABELS[k] for k in checked["reasons"]}},
        "results": results,
        "technical_sheet": sheet,
        "config": dict(config),
    }


# ---------------------------------------------------------------- waves


def compare_waves(current: Mapping[str, Any], previous: Mapping[str, Any]) -> dict[str, Any]:
    """Tracking between two waves of the same questionnaire, matched by question and option text.

    The change is in percentage points. Whether it exceeds sampling noise (a two-proportion test on
    the effective sizes) is only stated when both waves are declared probability samples; for open
    participation the change is described, never certified.
    """
    certify = bool(current.get("inference_authorized")) and bool(previous.get("inference_authorized"))
    old_questions = {_norm(q.get("question")): q for q in previous.get("results") or []}
    questions = []
    for question in current.get("results") or []:
        before = old_questions.get(_norm(question.get("question")))
        # A wave with no answers to this question has nothing to compare against.
        if before is None or not question.get("answered") or not before.get("answered"):
            continue
        old_options = {_norm(o.get("label")): o for o in before.get("options") or []}
        n1, n2 = float(question.get("effective_n") or 0), float(before.get("effective_n") or 0)
        rows = []
        for option in question.get("options") or []:
            old = old_options.get(_norm(option.get("label")))
            if old is None:
                continue
            p1, p2 = float(option.get("share") or 0), float(old.get("share") or 0)
            significant = None
            if certify and n1 > 0 and n2 > 0:
                pooled = (p1 * n1 + p2 * n2) / (n1 + n2)
                se = math.sqrt(pooled * (1 - pooled) * (1 / n1 + 1 / n2)) if 0 < pooled < 1 else 0
                z = abs(p1 - p2) / se if se else 0.0
                significant = z >= Z.get(float(current.get("sample", {}).get("confidence") or 0.95), 1.96)
            rows.append({"label": option.get("label"), "current": round(p1, 4), "previous": round(p2, 4),
                         "change": round(p1 - p2, 4), "significant": significant})
        if rows:
            questions.append({"question": question.get("question"), "current_n": question.get("answered"),
                              "previous_n": before.get("answered"), "options": rows})
    return {"contract_version": "surveys.waves.v1", "certified": certify, "questions": questions,
            "matched_questions": len(questions)}
