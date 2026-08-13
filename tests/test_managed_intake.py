from __future__ import annotations

from eval.managed_intake import (
    contextualize_questions,
    discovery_operations,
    resource_options,
    resource_prompt_context,
)


def test_discovery_operations_are_exact_and_reviewed() -> None:
    available = {
        "slack.list_channels", "slack.send_message", "linear.list_teams",
    }
    assert discovery_operations("slack", available) == ("slack.list_channels",)
    assert discovery_operations("linear", available) == ("linear.list_teams",)
    assert discovery_operations("unknown", available) == ()


def test_resource_reduction_keeps_labels_but_drops_ids_and_content() -> None:
    output = {
        "data": {
            "channels": [
                {"id": "C-secret-1", "name": "commercial", "message": "private"},
                {"id": "C-secret-2", "name": "support"},
            ],
            "token": "must-not-leak",
        },
    }
    rows = resource_options(
        output, app="slack", operation="slack.list_channels",
    )
    assert [row["label"] for row in rows] == ["commercial", "support"]
    rendered = repr(rows)
    assert "C-secret" not in rendered
    assert "private" not in rendered
    assert "must-not-leak" not in rendered


def test_resource_prompt_context_is_identifier_free_and_bounded() -> None:
    context = resource_prompt_context([
        {"app": "linear", "type": "team", "label": "Produit",
         "source_operation": "linear.list_teams", "id": "forbidden"},
        {"app": "slack", "type": "channel", "label": "commercial"},
    ])
    assert "linear: Produit" in context
    assert "slack: commercial" in context
    assert "forbidden" not in context
    assert "ID technique" in context


def test_questions_use_real_connected_resource_names() -> None:
    questions = [
        {"key": "channel", "q": "Dans quel canal Slack envoyer le résumé ?", "opts": []},
        {"key": "frequency", "q": "À quelle fréquence ?", "opts": ["Chaque jour"]},
    ]
    result = contextualize_questions(questions, [
        {"app": "slack", "label": "commercial"},
        {"app": "slack", "label": "support"},
    ])
    assert result[0]["opts"] == ["commercial", "support"]
    assert result[0]["source"] == "connected_resources"
    assert result[1]["opts"] == ["Chaque jour"]


def test_one_obvious_resource_does_not_create_a_fake_choice() -> None:
    result = contextualize_questions(
        [{"key": "channel", "q": "Quel canal Slack ?", "opts": []}],
        [{"app": "slack", "label": "commercial"}],
    )
    assert result[0]["opts"] == []
