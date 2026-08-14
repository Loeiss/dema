from __future__ import annotations

from eval.managed_intake import (
    contextualize_questions,
    discovery_operations,
    intake_default_context,
    resource_bindings,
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


def test_private_resource_binding_retains_id_only_on_explicit_private_api() -> None:
    output = {"data": {"channels": [{"id": "C-private", "name": "commercial"}]}}

    public = resource_options(output, app="slack", operation="slack.list_channels")
    private = resource_bindings(output, app="slack", operation="slack.list_channels")

    assert "C-private" not in repr(public)
    assert private == ({
        "app": "slack", "type": "channel", "label": "commercial",
        "source_operation": "slack.list_channels", "identifier": "C-private",
        "identifier_key": "id",
    },)


def test_resource_prompt_context_is_identifier_free_and_bounded() -> None:
    context = resource_prompt_context([
        {"app": "linear", "type": "team", "label": "Produit",
         "source_operation": "linear.list_teams", "id": "forbidden"},
        {"app": "slack", "type": "channel", "label": "commercial"},
    ])
    assert "linear [team]: Produit" in context
    assert "slack [channel]: commercial" in context
    assert "forbidden" not in context
    assert "ID technique" in context


def test_questions_use_real_connected_resource_names() -> None:
    questions = [
        {"key": "channel", "q": "Dans quel canal Slack envoyer le résumé ?", "opts": []},
        {"key": "frequency", "q": "À quelle fréquence ?", "opts": ["Chaque jour"]},
    ]
    result = contextualize_questions(questions, [
        {"app": "slack", "type": "channel", "label": "commercial"},
        {"app": "slack", "type": "channel", "label": "support"},
    ])
    assert result[0]["opts"] == ["commercial", "support"]
    assert result[0]["source"] == "connected_resources"
    assert result[1]["opts"] == ["Chaque jour"]


def test_one_obvious_resource_is_resolved_without_a_question() -> None:
    result = contextualize_questions(
        [{"key": "channel", "q": "Quel canal Slack ?", "opts": []}],
        [{"app": "slack", "type": "channel", "label": "commercial"}],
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
            {"app": "slack", "type": "channel", "label": "commercial"},
            {"app": "slack", "type": "channel", "label": "support"},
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
            {"app": "slack", "type": "channel", "label": "commercial"},
            {"app": "slack", "type": "channel", "label": "support"},
        ],
        request_text=request,
    )
    assert result == [{
        "q": "Dans votre document Google Sheets, où se trouve la liste ?",
        "opts": [], "multi": False, "source": "resource_unresolved",
    }]


def test_unverified_model_resource_options_are_never_shown() -> None:
    result = contextualize_questions(
        [{"q": "Quel canal Slack reçoit le résumé ?", "opts": [
            "Slack commercial", "Slack général", "Slack équipe",
        ]}],
        [],
    )
    assert result == [{
        "q": "Quel canal Slack reçoit le résumé ?", "opts": [],
        "multi": False, "source": "resource_unresolved",
    }]


def test_resource_question_wording_is_normalized() -> None:
    result = contextualize_questions(
        [
            {"q": "Quelle chaîne Slack reçoit le bilan ?", "opts": []},
            {"q": "Quel tableau Google Sheets faut-il utiliser ?", "opts": []},
        ],
        [],
    )
    assert [row["q"] for row in result] == [
        "Quel canal Slack reçoit le bilan ?",
        "Quel classeur Google Sheets faut-il utiliser ?",
    ]


def test_notion_pages_are_not_offered_as_databases() -> None:
    result = contextualize_questions(
        [{"q": "Quel est le nom de la base Notion à utiliser ?",
          "opts": ["New doc", "New task", "App Launch"]}],
        [
            {"app": "notion", "type": "page", "label": "New doc"},
            {"app": "notion", "type": "page", "label": "New task"},
        ],
    )
    assert result[0]["opts"] == []
    assert result[0]["source"] == "resource_unresolved"


def test_named_verified_notion_page_removes_model_database_question() -> None:
    result = contextualize_questions(
        [{"q": "Quel est le nom de la base Notion à utiliser ?", "opts": []}],
        [
            {"app": "notion", "type": "page", "label": "Your first doc"},
            {"app": "notion", "type": "page", "label": "Another page"},
        ],
        request_text="Crée les entrées Notion dans la page Your first doc.",
    )
    assert result == []


def test_notion_database_and_drive_spreadsheet_are_typed_choices() -> None:
    questions = [
        {"q": "Quelle base Notion utiliser ?", "opts": []},
        {"q": "Quel est le nom exact du Google Sheet de suivi ?", "opts": []},
    ]
    resources = [
        {"app": "notion", "type": "page", "label": "Wrong page"},
        {"app": "notion", "type": "database", "label": "Prospects"},
        {"app": "googledrive", "type": "spreadsheet", "label": "Suivi 2026"},
        {"app": "googledrive", "type": "file", "label": "Contrat.pdf"},
        {"app": "googledrive", "type": "spreadsheet", "label": "Archive"},
    ]
    result = contextualize_questions(questions, resources)
    assert len(result) == 1
    assert result[0]["opts"] == ["Suivi 2026", "Archive"]


def test_duplicate_slack_destination_question_is_collapsed() -> None:
    result = contextualize_questions(
        [
            {"q": "Quel canal Slack reçoit le résumé ?", "opts": []},
            {"q": "Quel canal Slack reçoit le bilan final ?", "opts": []},
        ],
        [],
        request_text="Envoyer le résumé et le bilan final sur Slack.",
    )
    assert len(result) == 1


def test_resource_reduction_classifies_notion_and_spreadsheets() -> None:
    notion = resource_options(
        {"data": [
            {"id": "page-secret", "object": "page", "title": "New doc"},
            {"id": "db-secret", "object": "database", "title": "Prospects"},
        ]},
        app="notion", operation="notion.search_pages",
    )
    drive = resource_options(
        {"data": [{
            "id": "sheet-secret", "name": "Suivi 2026",
            "mimeType": "application/vnd.google-apps.spreadsheet",
        }]},
        app="googledrive", operation="google_drive.find_files",
    )
    assert [(row["type"], row["label"]) for row in notion] == [
        ("page", "New doc"), ("database", "Prospects"),
    ]
    assert [(row["type"], row["label"]) for row in drive] == [
        ("spreadsheet", "Suivi 2026"),
    ]


def test_notion_nested_statuses_and_icons_are_not_resources() -> None:
    rows = resource_options(
        {"data": [{
            "id": "page-secret", "object": "page",
            "icon": {"id": "icon-secret", "name": "airplane"},
            "properties": {
                "Status": {"id": "status-secret", "name": "Draft"},
                "Name": {"id": "title-secret", "type": "title",
                         "title": [{"plain_text": "Prospects prioritaires"}]},
            },
        }]},
        app="notion", operation="notion.search_pages",
    )
    assert [(row["type"], row["label"]) for row in rows] == [
        ("page", "Prospects prioritaires"),
    ]
