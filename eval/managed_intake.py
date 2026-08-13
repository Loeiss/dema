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


def resource_options(
    output: Any, *, app: str, operation: str, maximum: int = 40,
) -> tuple[dict[str, str], ...]:
    """Reduce one provider read to label-only resource choices.

    IDs are used only to recognize stable resource objects and are intentionally
    discarded. The final executor resolves a selected label again server-side.
    """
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
                label = _nested_title(value)
                if label:
                    kind = str(identifier_key).replace("Id", "_id")
                    kind = kind.replace("_id", "").strip("_") or "resource"
                    identity = (kind, label.casefold())
                    if identity not in seen:
                        seen.add(identity)
                        result.append({
                            "app": str(app)[:100], "type": kind[:80],
                            "label": label, "source_operation": str(operation)[:180],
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
    grouped: dict[str, list[str]] = {}
    for raw in resources:
        app = _scalar(raw.get("app"), maximum=100)
        label = _scalar(raw.get("label"), maximum=160)
        if not app or not label:
            continue
        labels = grouped.setdefault(app, [])
        if label not in labels and len(labels) < 20:
            labels.append(label)
    if not grouped:
        return ""
    lines = ["RESSOURCES ACCESSIBLES APRÈS CONNEXION (noms uniquement):"]
    for app in sorted(grouped):
        lines.append(f"- {app}: " + ", ".join(grouped[app]))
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
    choices: dict[str, list[str]] = {}
    for resource in resources:
        app = _scalar(resource.get("app"), maximum=100)
        label = _scalar(resource.get("label"), maximum=160)
        if app and label and label not in choices.setdefault(app, []):
            choices[app].append(label)
    aliases = {
        "slack": ("slack", "canal"),
        "notion": ("notion", "base", "page"),
        "googledrive": ("drive", "dossier", "fichier"),
        "linear": ("linear", "équipe", "equipe", "projet"),
        "gmail": ("gmail", "libellé", "libelle", "label"),
        "airtable": ("airtable", "base"),
        "github": ("github", "dépôt", "depot", "repository"),
    }
    request = str(request_text or "").casefold()
    resolved_apps: set[str] = set()
    result: list[dict[str, Any]] = []
    for row in rows:
        question = str(row.get("q") or "").casefold()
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
        matched = [
            app for app, words in aliases.items()
            if app in choices and any(word in question for word in words)
        ]
        if len(matched) != 1:
            result.append(row)
            continue
        app = matched[0]
        labels = choices[app][:12]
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
        if len(labels) > 1:
            row["opts"] = labels
            row["multi"] = False
            row["source"] = "connected_resources"
        result.append(row)
    return result
