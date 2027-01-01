"""What the operations board says is wrong always comes with the place where it is solved."""

from urllib.parse import parse_qs, urlsplit

from services.ai_provider_status import build_ai_provider_status_public_view
from services.operational_intelligence import (
    _build_ai_operational_brief,
    _build_alerts,
    _build_next_best_actions,
    _build_trends,
)


def _metrics(**over):
    tickets = {"summary": {"overdue": 2, "unassigned": 1, "whatsapp": 3, **over.get("tickets", {})}}
    surveys = {"summary": {"votaciones_live": 1, "responses": 0}}
    chats = {"summary": {"whatsapp_messages": 4, "handoff_rate": 40}}
    team = {"summary": {"employees": 0}, "coverage": {"uncovered_categories": ["bacheo"]}}
    heatmap = {"hotspots": [{"id": "celda", "count": 8, "top_categories": [{"key": "bacheo"}], "top_channels": []}]}
    shop = {"summary": {"orders_needing_review": 1}}
    return tickets, surveys, chats, team, heatmap, shop


def test_every_alert_and_action_says_where_it_is_solved_in_plain_words():
    tickets, surveys, chats, team, heatmap, shop = _metrics()
    alerts = _build_alerts(tickets, surveys, chats, team, heatmap, shop)
    actions = _build_next_best_actions(tickets, surveys, chats, team, heatmap, alerts, shop)
    assert {item["reason_code"] for item in alerts} == {
        "tickets_overdue", "tickets_unassigned", "whatsapp_without_team", "live_vote_without_responses",
        "high_handoff_rate", "assisted_orders_need_review", "heatmap_hotspot",
    }
    for item in [*alerts, *actions]:
        assert item["title"] and item["action_label"] not in ("", "Abrir"), item
        assert item["href"].startswith("/") and not item["href"].startswith(("//", "/api")), item
        said = " ".join(str(item.get(key) or "") for key in ("title", "message", "description", "action_label")).lower()
        for word in ("ownership", "sla", "handoff", "hotspot", "intents", "backend", "tickets"):
            assert word not in said, (word, item)


def test_counts_are_written_in_singular_and_plural():
    tickets, surveys, chats, team, heatmap, shop = _metrics()
    alerts = {item["reason_code"]: item for item in _build_alerts(tickets, surveys, chats, team, heatmap, shop)}
    assert alerts["tickets_overdue"]["message"] == "2 casos pasaron su plazo de respuesta."
    assert alerts["tickets_unassigned"]["message"] == "1 caso sin nadie asignado."
    assert alerts["assisted_orders_need_review"]["message"] == "1 pedido espera que alguien lo confirme."


def test_the_way_out_of_each_queue_problem_filters_the_tray():
    tickets, surveys, chats, team, heatmap, shop = _metrics()
    actions = {item["id"]: item for item in _build_next_best_actions(tickets, surveys, chats, team, heatmap, [], shop)}
    overdue = parse_qs(urlsplit(actions["review_overdue_tickets"]["href"]).query)
    alone = parse_qs(urlsplit(actions["assign_unassigned_tickets"]["href"]).query)
    assert overdue["sla"] == ["overdue"] and "estado" not in overdue
    assert alone["agent"] == ["unassigned"] and "sla" not in alone


def test_a_quiet_day_is_said_as_such():
    quiet = {"summary": {}}
    actions = _build_next_best_actions(quiet, quiet, quiet, quiet, {}, [])
    brief = _build_ai_operational_brief(summary={}, alerts=[], next_best_actions=actions, heatmap={})
    assert [item["reason_code"] for item in actions] == ["all_clear"]
    assert brief["headline"] == "Todo al día" and brief["narrative"] == "No hay nada urgente para resolver."


def test_comparisons_carry_their_name():
    items = _build_trends({"whatsapp_messages": 3}, {})["items"]
    assert all(item["label"] and "_" not in item["label"] for item in items)


def test_configuration_names_are_only_for_whoever_runs_the_platform():
    source = {"openai_suite": {"capabilities": {"vision": {"configuration_env": ["OPENAI_VISION_MODEL"]}}}}
    platform = build_ai_provider_status_public_view(source)
    client = build_ai_provider_status_public_view(source, include_configuration=False)
    assert platform["openai_suite"]["capabilities"]["vision"]["configuration_env"] == ["OPENAI_VISION_MODEL"]
    assert all(not item["configuration_env"] for item in client["openai_suite"]["capabilities"].values())
