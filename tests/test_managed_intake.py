from __future__ import annotations

from eval.managed_intake import (
    contextualize_questions,
    discovery_operations,
    intake_default_context,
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


def test_one_obvious_resource_is_resolved_without_a_question() -> None:
    result = contextualize_questions(
        [{"key": "channel", "q": "Quel canal Slack ?", "opts": []}],
        [{"app": "slack", "label": "commercial"}],
    )
    assert result == []


def test_named_connected_resource_is_resolved_and_duplicate_destination_removed() -> None:
    result = contextualize_questions(
        [
            {"q": "Quelle est l'adresse du canal Slack commercial ?", "opts": []},
            {"q": "Le bilan doit-il aller au même canal Slack ?",
             "opts": ["Même canal", "Un autre canal"]},
        ],
        [
            {"app": "slack", "label": "commercial"},
            {"app": "slack", "label": "support"},
        ],
        request_text="Publie le résumé et le bilan dans le canal Slack commercial.",
    )
    assert result == []


def test_implementation_defaults_remove_email_and_score_questions() -> None:
    request = (
        "Calcule un score selon le statut HubSpot, la récence du dernier échange "
        "et la présence d'une réponse. Ignore les emails invalides."
    )
    result = contextualize_questions(
        [
            {"q": "Quelle formule utilisez-vous pour attribuer le score sur 100 ?",
             "opts": []},
            {"q": "Quand un email est-il valide : @, domaine ou autre règle ?",
             "opts": []},
            {"q": "Quel seuil déclenche la relance ?", "opts": []},
        ],
        [],
        request_text=request,
    )
    assert [row["q"] for row in result] == ["Quel seuil déclenche la relance ?"]
    defaults = intake_default_context(request)
    assert "Score de priorité recommandé sur 100" in defaults
    assert "Email valide" in defaults
    assert "opportunity=40" in defaults


def test_reported_complex_intake_keeps_only_the_real_sheet_decision() -> None:
    request = (
        "Calcule un score selon le statut HubSpot, la récence et la réponse, ignore "
        "les emails invalides, puis publie le résumé et le bilan dans le canal "
        "Slack commercial et mets les contacts dans mon Google Sheet."
    )
    questions = [
        {"q": "Quelle est l'adresse du canal Slack commercial ?", "opts": []},
        {"q": "Quelle formule utilisez-vous pour attribuer le score ?", "opts": []},
        {"q": "Un email est-il valide avec @ et un domaine ?", "opts": []},
        {"q": "Dans votre document Google Sheets, où se trouve la liste ?",
         "opts": ["Un nouveau tableau", "Un tableau existant"]},
        {"q": "Le bilan doit-il aller au même canal Slack ?",
         "opts": ["Même canal", "Un autre canal"]},
    ]
    result = contextualize_questions(
        questions,
        [
            {"app": "slack", "label": "commercial"},
            {"app": "slack", "label": "support"},
        ],
        request_text=request,
    )
    assert result == [questions[3]]
