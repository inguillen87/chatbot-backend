"""Survey inference: the numbers a pollster publishes, checked against known values."""
from datetime import datetime, timedelta, timezone

import pytest

from services import encuestas_inferencia as inf

R = inf.Respondent


def test_margin_of_error_matches_the_textbook_values():
    assert round(inf.margin_of_error(0.5, 1000), 4) == 0.031           # ±3.1 % with 1,000 cases
    assert round(inf.margin_of_error(0.5, 400), 4) == 0.049            # ±4.9 % with 400
    assert round(inf.margin_of_error(0.5, 1000, confidence=0.99), 4) == 0.0407
    # A known small universe narrows it: 1,000 interviews out of 5,000 people.
    assert round(inf.margin_of_error(0.5, 1000, universe=5000), 4) == 0.0277
    assert inf.margin_of_error(0.5, 0) == 1.0


def test_wilson_interval():
    low, high = inf.wilson(50, 100)
    assert (round(low, 4), round(high, 4)) == (0.4038, 0.5962)
    low, high = inf.wilson(0, 20)
    assert low == 0.0 and 0.15 < high < 0.17                       # never negative, still informative


def test_raking_reaches_the_targets_and_reports_the_cost_in_precision():
    people = [R(i, {"genero": "Mujer"}, {1: frozenset({10})}) for i in range(70)] + \
             [R(100 + i, {"genero": "Varón"}, {1: frozenset({11})}) for i in range(30)]
    result = inf.rake(people, [{"field": "genero", "targets": {"Mujer": 50, "varon": 50}}])
    assert result["converged"] is True
    assert round(result["weights"][0], 4) == 0.7143 and round(result["weights"][100], 4) == 1.6667
    assert round(inf.effective_n(result["weights"].values()), 1) == 84.0
    report = result["variables"][0]["categories"]
    assert [(c["category"], c["sample"], c["weighted"]) for c in report] == [("Mujer", 0.7, 0.5), ("varon", 0.3, 0.5)]
    weighted = inf.estimates(people, result["weights"], 1, [10, 11], weighted=True)
    assert [row["share"] for row in weighted["options"]] == [0.5, 0.5]
    raw = inf.estimates(people, result["weights"], 1, [10, 11], weighted=False)
    assert [row["share"] for row in raw["options"]] == [0.7, 0.3] and raw["leader_is_clear"] is True
    assert weighted["leader_is_clear"] is False                     # 50/50: a technical tie


def test_raking_two_variables_and_trimming_extreme_weights():
    people = []
    for i in range(200):
        sex = "Mujer" if i < 150 else "Varón"
        age = "16-29" if i % 10 == 0 else "30+"
        people.append(R(i, {"genero": sex, "rango_etario": age}, {}))
    result = inf.rake(people, [{"field": "genero", "targets": {"Mujer": 0.5, "Varón": 0.5}},
                               {"field": "rango_etario", "targets": {"16-29": 0.3, "30+": 0.7}}])
    weights = result["weights"]
    assert max(weights.values()) / (sum(weights.values()) / len(weights)) <= inf.MAX_WEIGHT_RATIO + 1e-9
    by_age = {v["field"]: v for v in result["variables"]}["rango_etario"]["categories"]
    # Young people are 10 % of the sample and must weigh 30 %: capping weights at 5× keeps it
    # close (and reported), instead of letting a few people count for many.
    assert abs(by_age[0]["weighted"] - 0.3) < 0.03 and result["trimmed"] > 0


def test_a_target_category_with_nobody_is_reported_not_invented():
    people = [R(i, {"barrio": "Centro"}, {}) for i in range(10)]
    result = inf.rake(people, [{"field": "barrio", "targets": {"Centro": 0.6, "Andorra": 0.4}}])
    assert result["variables"][0]["empty_categories"] == ["Andorra"]


def test_quality_flags_straight_lining_copied_answers_and_bursts():
    t0 = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
    careful = R(1, {}, {1: frozenset({10}), 2: frozenset({21})}, positions={1: 0, 2: 1, 3: 2, 4: 0},
                texts={9: "Más luminarias en la plaza"}, submitted_at=t0)
    lazy = R(2, {}, {1: frozenset({10})}, positions={1: 0, 2: 0, 3: 0, 4: 0}, submitted_at=t0)
    copies = [R(10 + i, {}, {1: frozenset({11})}, texts={9: "Voten por el cambio que necesita la ciudad!"},
                submitted_at=t0 + timedelta(hours=i)) for i in range(3)]
    burst = [R(20 + i, {}, {1: frozenset({12}), 2: frozenset({22}), 3: frozenset({31})},
               submitted_at=t0 + timedelta(seconds=30 * i)) for i in range(5)]
    report = inf.quality([careful, lazy, *copies, *burst])
    assert 1 not in report["flagged_ids"]
    assert report["reasons"] == {"straight_lining": 1, "copied_open_answer": 3, "identical_burst": 5}
    assert report["flagged"] == 9 and report["score"] == 0.1


def test_technical_sheet_reads_like_a_published_one():
    sheet = inf.technical_sheet(
        title="Prioridades del barrio", organization="Municipalidad de Junín", universe_label="Mayores de 16",
        universe=60000, n=812, n_eff=700.0, channels={"whatsapp": 600, "web": 212},
        first=datetime(2026, 11, 1), last=datetime(2026, 11, 20), weighting=["sexo", "edad"],
        confidence=0.95, excluded=14, design="probability")
    values = {line["label"]: line["value"] for line in sheet["lines"]}
    assert values["Muestra"] == "812 respuestas válidas (14 excluidas por calidad)"
    assert values["Método"] == "Autoadministrada por WhatsApp (600), web (212)"
    assert values["Fechas"] == "Del 01/11/2026 al 20/11/2026"
    assert values["Ponderación"] == "Por sexo, edad"
    assert values["Margen de error"] == "±3.7 % con 95 % de confianza (máximo, p = 50 %)"
    assert "diseño probabilístico declarado" in sheet["note"]


def test_open_participation_gets_no_margin_of_error():
    """Publishing a margin for an open, self-selected sample would mislead (AAPOR); the sheet says so."""
    common = dict(title="Consulta", organization="Ciudad Demo", universe_label=None, universe=None, n=500,
                  n_eff=500.0, channels={"whatsapp": 500}, first=None, last=None, weighting=[], confidence=0.95,
                  excluded=0)
    open_call = inf.technical_sheet(**common, design="nonprobability")
    values = {line["label"]: line["value"] for line in open_call["lines"]}
    assert open_call["margin_of_error"] is None
    assert values["Margen de error"] == "No corresponde: la muestra no es probabilística"
    assert "declará un diseño probabilístico" in open_call["note"]
    census = inf.technical_sheet(**common, design="census")
    assert {l["label"]: l["value"] for l in census["lines"]}["Margen de error"].startswith("Sin error muestral")
    people = [R(i, {}, {1: frozenset({10 if i < 60 else 11})}) for i in range(100)]
    row = inf.estimates(people, {}, 1, [10, 11], weighted=False, intervals=False)
    assert row["options"][0]["share"] == 0.6 and row["options"][0]["low"] is None and row["leader_is_clear"] is None


def test_population_tables_can_say_mujer_while_the_form_stored_femenino():
    people = [R(i, {"genero": "femenino" if i < 70 else "masculino"}, {1: frozenset({10})}) for i in range(100)]
    raked = inf.rake(people, [{"field": "genero", "targets": {"Mujer": 50, "Varón": 50}}])
    assert round(raked["weights"][0], 4) == round(50 / 70, 4)
    shown = inf.composition(people)["genero"]
    assert shown[0] == {"category": "Mujeres", "key": "femenino", "count": 70, "share": 0.7}


def test_a_quick_popular_vote_is_not_a_burst():
    """One question, many people choosing the same option within minutes: that is a vote, not fraud."""
    t0 = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
    voters = [R(i, {}, {1: frozenset({10})}, submitted_at=t0 + timedelta(seconds=10 * i)) for i in range(40)]
    assert inf.quality(voters)["flagged"] == 0


def test_crosstab_reads_each_group_and_hides_tiny_ones():
    people = ([R(i, {"genero": "femenino"}, {1: frozenset({10 if i < 30 else 11})}) for i in range(40)]
              + [R(100 + i, {"genero": "masculino"}, {1: frozenset({11})}) for i in range(20)]
              + [R(200 + i, {"genero": "no_binario"}, {1: frozenset({10})}) for i in range(2)])
    table = inf.crosstabs(people, {}, 1, [10, 11], {10: "Plaza", 11: "Calles"}, weighted=False)["genero"]
    women = next(row for row in table if row["category"] == "Mujeres")
    assert [o["share"] for o in women["options"]] == [0.75, 0.25]
    assert next(row for row in table if row["category"] == "Varones")["options"][1]["share"] == 1.0
    tiny = next(row for row in table if row["n"] == 2)
    assert tiny["too_few"] is True and tiny["options"] == []


def _wave(share_a, n, authorized):
    return {"inference_authorized": authorized, "sample": {"confidence": 0.95}, "results": [{
        "question": "¿Qué obra querés?", "answered": n, "effective_n": n,
        "options": [{"label": "Plaza", "share": share_a}, {"label": "Calles", "share": 1 - share_a}]}]}


def test_waves_match_by_text_and_certify_only_probability_samples():
    open_call = inf.compare_waves(_wave(0.55, 400, False), {**_wave(0.45, 400, False),
                                  "results": [{**_wave(0.45, 400, False)["results"][0], "question": "¿QUÉ OBRA QUERÉS?"}]})
    row = open_call["questions"][0]["options"][0]
    assert row["change"] == 0.1 and row["significant"] is None and open_call["certified"] is False
    certified = inf.compare_waves(_wave(0.55, 400, True), _wave(0.45, 400, True))
    assert certified["questions"][0]["options"][0]["significant"] is True
    noise = inf.compare_waves(_wave(0.52, 100, True), _wave(0.50, 100, True))
    assert noise["questions"][0]["options"][0]["significant"] is False
    other = inf.compare_waves(_wave(0.5, 100, True), {**_wave(0.5, 100, True), "results": []})
    assert other["matched_questions"] == 0


def test_an_empty_wave_is_not_compared():
    empty = _wave(0.0, 0, False)
    empty["results"][0]["options"] = [{"label": "Plaza", "share": 0.0}, {"label": "Calles", "share": 0.0}]
    assert inf.compare_waves(_wave(0.5, 100, False), empty)["matched_questions"] == 0
