"""Connection-first intake helpers for direct Fluxo automations.

The module deliberately handles only public, tenant-safe metadata. Provider
responses are reduced in memory to human labels; raw records, identifiers,
messages and document contents never cross the HTTP boundary or enter prompts.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


class ManagedIntakeError(ValueError):
    """Raised when connection or discovery metadata is malformed."""


DISCOVERY_OPERATIONS: dict[str, tuple[str, ...]] = {
    "airtable": ("airtable.list_bases",),
    "github": ("github.list_repositories",),
    "gmail": ("gmail.list_labels",),
    "googledrive": ("google_drive.find_folders", "google_drive.find_files"),
    "linear": ("linear.list_teams",),
    "notion": ("notion.search_pages",),
    "slack": ("slack.list_channels",),
}

_ID_KEYS = (
    "id", "channel_id", "channelId", "page_id", "pageId", "database_id",
    "databaseId", "spreadsheet_id", "spreadsheetId", "team_id", "teamId",
    "folder_id", "folderId", "file_id", "fileId", "base_id", "baseId",
    "repository_id", "repositoryId",
)
_LABEL_KEYS = (
    "name", "title", "display_name", "displayName", "label", "identifier",
    "email", "full_name", "fullName",
)
_PRIVATE_BRANCHES = frozenset({
    "body", "content", "description", "html", "markdown", "message", "messages",
    "text", "token", "secret", "credentials", "authorization", "cookie",
})


def discovery_operations(app: str, available_operations: Iterable[str]) -> tuple[str, ...]:
    """Return exact, reviewed zero-input discovery reads for one application."""
    available = frozenset(str(value) for value in available_operations)
    return tuple(
        operation for operation in DISCOVERY_OPERATIONS.get(str(app), ())
        if operation in available
    )


def _scalar(value: Any, *, maximum: int) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    result = " ".join(str(value).split())
    return result[:maximum] if result else ""


def _nested_title(value: Any, depth: int = 0) -> str:
    """Extract a bounded display title without returning document content."""
    if depth > 4:
        return ""
    if isinstance(value, Mapping):
        for key in _LABEL_KEYS:
            label = _scalar(value.get(key), maximum=160)
            if label:
                return label
        for key in ("plain_text", "plainText"):
            label = _scalar(value.get(key), maximum=160)
            if label:
                return label
        for key, child in value.items():
            if str(key).lower() in _PRIVATE_BRANCHES:
                continue
            label = _nested_title(child, depth + 1)
            if label:
                return label
    elif isinstance(value, list):
        for child in value[:8]:
            label = _nested_title(child, depth + 1)
            if label:
                return label
    return ""


def _resource_kind(
    value: Mapping[str, Any], *, app: str, operation: str, identifier_key: str,
) -> str:
    """Classify a discovered object without guessing across resource families."""
    app_name = str(app).casefold()
    operation_name = str(operation).casefold()
    declared = " ".join(
        _scalar(value.get(key), maximum=80).casefold()
        for key in ("object", "type", "resource_type", "resourceType", "mimeType", "mime_type")
    )
    if app_name == "slack" and "channel" in operation_name:
        return "channel"
    if app_name == "notion":
        if "database" in declared or identifier_key in {"database_id", "databaseId"}:
            return "database"
        if "page" in declared or identifier_key in {"page_id", "pageId"}:
            return "page"
        return ""
    if app_name in {"googledrive", "google_drive"}:
        if "application/vnd.google-apps.spreadsheet" in declared:
            return "spreadsheet"
        if "application/vnd.google-apps.folder" in declared or "folder" in operation_name:
            return "folder"
        return "file"
    if app_name in {"google_sheets", "googlesheets"}:
        return "spreadsheet"
    if app_name == "linear" and "team" in operation_name:
        return "team"
    if app_name == "airtable" and "base" in operation_name:
        return "base"
    if app_name == "github" and "repositor" in operation_name:
        return "repository"
    if app_name == "gmail" and "label" in operation_name:
        return "label"
    kind = str(identifier_key).replace("Id", "_id")
    return kind.replace("_id", "").strip("_") or "resource"


def _resource_label(value: Mapping[str, Any], *, app: str) -> str:
    """Prefer the semantic title field over icons or nested status metadata."""
    if str(app).casefold() == "notion":
        properties = value.get("properties")
        if isinstance(properties, Mapping):
            ordered = list(properties.items())
            ordered.sort(key=lambda item: 0 if str(item[0]).casefold() in {
                "title", "name", "nom",
            } else 1)
            for _key, prop in ordered:
                if not isinstance(prop, Mapping):
                    continue
                if str(prop.get("type") or "").casefold() != "title" and not any(
                    key in prop for key in ("title", "plain_text", "plainText")
                ):
                    continue
                label = _nested_title(prop)
                if label:
                    return label
    return _nested_title(value)


def resource_options(
    output: Any, *, app: str, operation: str, maximum: int = 40,
) -> tuple[dict[str, str], ...]:
    """Reduce one provider read to label-only resource choices.

    IDs are used only to recognize stable resource objects and are intentionally
    discarded. The final executor resolves a selected label again server-side.
    """
    if not 1 <= int(maximum) <= 100:
        raise ManagedIntakeError("limite de ressources invalide")
    return tuple({
        "app": row["app"], "type": row["type"], "label": row["label"],
        "source_operation": row["source_operation"],
    } for row in _resource_records(
        output, app=app, operation=operation, maximum=maximum,
    ))


def resource_bindings(
    output: Any, *, app: str, operation: str, maximum: int = 40,
) -> tuple[dict[str, str], ...]:
    """Return private label-to-ID bindings for immediate server-side compilation.

    Unlike :func:`resource_options`, this function must never feed an HTTP response,
    model prompt or log. The identifier exists only long enough to replace a human
    resource label in a certified action input; the resulting IR is encrypted by the
    automation store.
    """
    return _resource_records(output, app=app, operation=operation, maximum=maximum)


def _resource_records(
    output: Any, *, app: str, operation: str, maximum: int,
) -> tuple[dict[str, str], ...]:
    """Extract bounded stable resources once for public options and private binding."""
    if not 1 <= int(maximum) <= 100:
        raise ManagedIntakeError("limite de ressources invalide")
    result: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    visited = 0

    def walk(value: Any, depth: int = 0) -> None:
        nonlocal visited
        if depth > 6 or len(result) >= maximum or visited >= 5_000:
            return
        visited += 1
        if isinstance(value, Mapping):
            identifier_key = next(
                (key for key in _ID_KEYS if _scalar(value.get(key), maximum=240)), None
            )
            if identifier_key is not None:
                kind = _resource_kind(
                    value, app=app, operation=operation,
                    identifier_key=identifier_key,
                )
                label = _resource_label(value, app=app) if kind else ""
                if label and kind:
                    identity = (kind, label.casefold())
                    if identity not in seen:
                        seen.add(identity)
                        result.append({
                            "app": str(app)[:100], "type": kind[:80],
                            "label": label, "source_operation": str(operation)[:180],
                            "identifier": _scalar(value.get(identifier_key), maximum=240),
                            "identifier_key": str(identifier_key)[:80],
                        })
            for key, child in value.items():
                if str(key).lower() in _PRIVATE_BRANCHES:
                    continue
                walk(child, depth + 1)
        elif isinstance(value, list):
            for child in value[:250]:
                walk(child, depth + 1)

    walk(output)
    return tuple(result)


def resource_prompt_context(resources: Iterable[Mapping[str, Any]]) -> str:
    """Build a bounded, identifier-free context block for clarification models."""
    grouped: dict[tuple[str, str], list[str]] = {}
    for raw in resources:
        app = _scalar(raw.get("app"), maximum=100)
        kind = _scalar(raw.get("type"), maximum=80) or "resource"
        label = _scalar(raw.get("label"), maximum=160)
        if not app or not label:
            continue
        labels = grouped.setdefault((app, kind), [])
        if label not in labels and len(labels) < 20:
            labels.append(label)
    if not grouped:
        return ""
    lines = ["RESSOURCES ACCESSIBLES APRÈS CONNEXION (noms uniquement):"]
    for app, kind in sorted(grouped):
        lines.append(f"- {app} [{kind}]: " + ", ".join(grouped[(app, kind)]))
    lines.append(
        "Utilise ces noms pour poser des choix concrets. Ne demande jamais un ID technique. "
        "S'il n'existe qu'un choix manifestement adapté, ne repose pas la question."
    )
    return "\n".join(lines)


def intake_default_context(request_text: str) -> str:
    """Expose deterministic product defaults so clarification does not ask trivia."""
    text = str(request_text or "").casefold()
    lines: list[str] = []
    if "email" in text or "e-mail" in text or "gmail" in text:
        lines.append(
            "- Email valide: valeur nettoyée, un seul @, partie locale non vide, "
            "domaine non vide contenant un point, aucun espace, longueur maximale 254."
        )
    if "score" in text and any(word in text for word in (
        "hubspot", "statut", "récence", "recence", "réponse", "reponse",
    )):
        lines.append(
            "- Score de priorité recommandé sur 100: lifecycle HubSpot "
            "opportunity=40, salesqualifiedlead=30, marketingqualifiedlead=20, "
            "lead=10, autre/inconnu=0; "
            "dernier échange <=7 jours: 35, 8–14 jours: 25, 15–30 jours: 10, "
            ">30 jours: 0; absence de réponse récente: 25, réponse récente: 0. "
            "La justification conserve séparément les trois contributions."
        )
    if not lines:
        return ""
    return (
        "RÈGLES MOTEUR DÉJÀ RÉSOLUES (ne pose aucune question à leur sujet):\n"
        + "\n".join(lines)
    )


def contextualize_questions(
    questions: Iterable[Mapping[str, Any]], resources: Iterable[Mapping[str, Any]],
    *, request_text: str = "",
) -> list[dict[str, Any]]:
    """Remove resolved questions and use real resource names for the remainder."""
    rows = [dict(row) for row in questions if isinstance(row, Mapping)]
    choices: dict[tuple[str, str], list[str]] = {}
    for resource in resources:
        app = _scalar(resource.get("app"), maximum=100)
        kind = _scalar(resource.get("type"), maximum=80) or "resource"
        label = _scalar(resource.get("label"), maximum=160)
        key = (app, kind)
        if app and label and label not in choices.setdefault(key, []):
            choices[key].append(label)

    def target_for(question: str) -> tuple[str, frozenset[str]] | None:
        if "slack" in question or "canal" in question:
            return "slack", frozenset({"channel"})
        if "notion" in question:
            if "base" in question or "database" in question:
                return "notion", frozenset({"database"})
            if "page" in question:
                return "notion", frozenset({"page"})
            return "notion", frozenset({"notion_resource", "page", "database"})
        if any(word in question for word in (
            "google sheet", "google sheets", "feuille google", "classeur google",
        )):
            return "google_sheets", frozenset({"spreadsheet"})
        if "drive" in question or "dossier" in question or "fichier" in question:
            return "googledrive", frozenset({"folder", "file"})
        if "linear" in question or "équipe linear" in question or "equipe linear" in question:
            return "linear", frozenset({"team"})
        if "gmail" in question or "libellé" in question or "libelle" in question:
            return "gmail", frozenset({"label"})
        if "airtable" in question:
            return "airtable", frozenset({"base"})
        if "github" in question or "dépôt" in question or "depot" in question:
            return "github", frozenset({"repository"})
        return None

    def labels_for(app: str, kinds: frozenset[str]) -> list[str]:
        source_apps = {app}
        if app == "google_sheets":
            source_apps.update({"googledrive", "google_drive", "googlesheets"})
        labels: list[str] = []
        for (source_app, kind), values in choices.items():
            if source_app not in source_apps or kind not in kinds:
                continue
            for value in values:
                if value not in labels:
                    labels.append(value)
        return labels[:12]
    request = str(request_text or "").casefold()
    resolved_apps: set[str] = set()
    asked_apps: set[str] = set()
    distinct_destinations = any(word in request for word in (
        "canaux différents", "canaux differents", "autre canal", "canal différent",
        "canal different", "destinations différentes", "destinations differentes",
    ))
    result: list[dict[str, Any]] = []
    for row in rows:
        question = str(row.get("q") or "").casefold()
        original_question = str(row.get("q") or "")
        normalized_question = original_question.replace("Quelle chaîne Slack", "Quel canal Slack")
        normalized_question = normalized_question.replace("Quelle chaine Slack", "Quel canal Slack")
        normalized_question = normalized_question.replace("chaîne Slack", "canal Slack")
        normalized_question = normalized_question.replace("chaine Slack", "canal Slack")
        normalized_question = normalized_question.replace("tableau Google Sheets", "classeur Google Sheets")
        if normalized_question != original_question:
            row["q"] = normalized_question
            question = normalized_question.casefold()
        if (
            ("email" in question or "e-mail" in question)
            and "valid" in question
            and any(word in question for word in ("critère", "critere", "@", "domaine"))
        ):
            continue
        if (
            "score" in question
            and any(word in question for word in ("formule", "règle", "regle", "attribu"))
            and "score" in request
            and any(word in request for word in (
                "hubspot", "statut", "récence", "recence", "réponse", "reponse",
            ))
        ):
            continue
        target = target_for(question)
        if target is None:
            result.append(row)
            continue
        app, kinds = target
        labels = labels_for(app, kinds)
        all_app_labels = labels_for(
            app, frozenset({
                "resource", "notion_resource", "page", "database", "spreadsheet",
                "folder", "file", "channel", "team", "base", "repository", "label",
            }),
        )
        request_matches = [
            label for label in all_app_labels
            if label.casefold().lstrip("#") in request
        ]
        if len(request_matches) == 1:
            # The customer already named one verified resource.  A model may call
            # a Notion page a "base" or a spreadsheet a "tableau"; the verified
            # resource wins and no contradictory clarification is shown.
            resolved_apps.add(app)
            continue
        exact = [
            label for label in labels
            if label.casefold().lstrip("#") in question
            or label.casefold().lstrip("#") in request
        ]
        if len(labels) == 1 or len(exact) == 1:
            resolved_apps.add(app)
            continue
        if app in resolved_apps and any(word in question for word in (
            "même", "meme", "également", "egalement", "aussi",
        )):
            continue
        if app in asked_apps and not distinct_destinations:
            continue
        if len(labels) > 1:
            row["opts"] = labels
            row["multi"] = False
            row["source"] = "connected_resources"
        else:
            # A model-generated option is not evidence that the resource exists.
            # Without a verified picker result the UI must collect free text.
            row["opts"] = []
            row["multi"] = False
            row["source"] = "resource_unresolved"
        asked_apps.add(app)
        result.append(row)
    return result
