"""Reusable certified recipes for common managed automation families.

The model selects capabilities, while these recipes own graph shape, resource
resolution, dataflow and write idempotency. Human labels are resolved by reads;
customers are never asked for provider IDs that Fluxo can discover safely.
"""
from __future__ import annotations

import re
from typing import Any

try:
    from .automation_ir import AutomationTrigger, Effect, TriggerKind
    from .managed_action_catalog import ManagedActionCatalog, ManagedCatalogError
    from .managed_planner import ManagedLogicalPlan, ManagedPlannerError
    from .runtime_orchestrator import LogicalAutomation, LogicalStep
    from .runtime_selector import TaskKind
except ImportError:  # pragma: no cover
    from automation_ir import AutomationTrigger, Effect, TriggerKind
    from managed_action_catalog import ManagedActionCatalog, ManagedCatalogError
    from managed_planner import ManagedLogicalPlan, ManagedPlannerError
    from runtime_orchestrator import LogicalAutomation, LogicalStep
    from runtime_selector import TaskKind


_CHANNEL = re.compile(
    r"(?i)\bcanal(?:\s+slack|\s+d['’]alerte)?\s*(?:[:#-]\s*)?"
    r"([a-z0-9][a-z0-9_.-]{0,79})\b"
)
_HASH_CHANNEL = re.compile(r"(?<![\w-])#([a-z0-9][a-z0-9_.-]{0,79})\b", re.I)
_SEARCH = re.compile(
    r"(?i)\b(?:contenant|contiennent|avec(?:\s+les mots?)?)\s+"
    r"(.+?)(?=\s+puis\b|\s+et\s+envoi|[.;]|$)"
)


def _channel(text: str) -> str | None:
    match = _CHANNEL.search(str(text or ""))
    if match is None:
        match = _HASH_CHANNEL.search(str(text or ""))
    return match.group(1) if match else None


def _search_query(text: str) -> str | None:
    match = _SEARCH.search(str(text or ""))
    if not match:
        return None
    value = match.group(1).strip(" \t\n\r'\"")
    return value[:160] if value else None


def detects_slack_search_alert(text: str) -> bool:
    value = str(text or "").lower()
    return "slack" in value \
        and any(word in value for word in (
            "cherche", "recherche", "trouve", "surveille", "détect", "detect", "repère", "repere",
        )) \
        and "message" in value \
        and any(word in value for word in (
            "alerte", "alert", "notifi", "prévien", "previen",
        ))


def detects_notion_slack_digest(text: str) -> bool:
    value = str(text or "").lower()
    return "notion" in value and "slack" in value \
        and any(word in value for word in ("modifi", "édit", "edit", "chang")) \
        and any(word in value for word in (
            "résum", "resum", "récap", "recap", "digest", "synthèse", "synthese",
        ))


def detects_hubspot_company_report(text: str) -> bool:
    value = str(text or "").lower()
    return "hubspot" in value and any(word in value for word in (
        "entreprise", "company", "société", "societe", "compagnie", "organisation",
    )) \
        and any(word in value for word in ("domaine", "site web", "site internet")) \
        and "contact" in value \
        and any(word in value for word in ("rapport", "tableau", "liste"))


def common_vertical_required_operations(text: str) -> tuple[str, ...] | None:
    if detects_slack_search_alert(text):
        return ("slack.find_channels", "slack.search_messages", "slack.send_message")
    if detects_notion_slack_digest(text):
        return ("notion.search_pages", "slack.find_channels", "slack.send_message")
    if detects_hubspot_company_report(text):
        return ("hubspot.list_companies", "hubspot.list_contacts")
    return None


def common_vertical_missing_values(text: str) -> tuple[dict[str, str], ...]:
    rows: list[dict[str, str]] = []
    if detects_slack_search_alert(text):
        if _search_query(text) is None:
            rows.append({"key": "slack_search", "question": "Quels mots faut-il rechercher dans Slack ?"})
        if _channel(text) is None:
            rows.append({"key": "slack_channel", "question": "Dans quel canal Slack envoyer l’alerte ?"})
    elif detects_notion_slack_digest(text) and _channel(text) is None:
        rows.append({"key": "slack_channel", "question": "Dans quel canal Slack envoyer le résumé ?"})
    return tuple(rows)


FORMAT_SLACK_ALERT = r'''import json, sys
payload = json.load(sys.stdin)

def rows(value, depth=0):
    if depth > 6:
        return []
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return []
    for key in ("results", "items", "matches", "messages", "channels"):
        if isinstance(value.get(key), list):
            return value[key]
    for key in ("data", "response", "result"):
        found = rows(value.get(key), depth + 1)
        if found:
            return found
    return []

channel_name = str(payload.get("channel_name") or "").lstrip("#")
channel_id = ""
for channel in rows(payload.get("channels")):
    if not isinstance(channel, dict):
        continue
    name = str(channel.get("name") or "").lstrip("#")
    if name.casefold() == channel_name.casefold():
        channel_id = str(channel.get("id") or channel.get("channel_id") or "")
        break
messages = rows(payload.get("messages"))[:50]
lines = ["Alerte Slack — " + str(len(messages)) + " message(s) correspondant(s)"]
for message in messages[:20]:
    if not isinstance(message, dict):
        continue
    text = str(message.get("text") or message.get("content") or "").replace("\n", " ")[:400]
    if text:
        lines.append("• " + text)
print(json.dumps({"channel_id": channel_id, "count": len(messages),
                  "markdown_text": "\n".join(lines)}, ensure_ascii=False))
'''


FORMAT_NOTION_DIGEST = r'''import json, sys
from datetime import datetime, timedelta, timezone

payload = json.load(sys.stdin)

def rows(value, depth=0):
    if depth > 6:
        return []
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return []
    for key in ("results", "items", "pages", "channels"):
        if isinstance(value.get(key), list):
            return value[key]
    for key in ("data", "response", "result"):
        found = rows(value.get(key), depth + 1)
        if found:
            return found
    return []

channel_name = str(payload.get("channel_name") or "").lstrip("#")
channel_id = ""
for channel in rows(payload.get("channels")):
    if isinstance(channel, dict) and str(channel.get("name") or "").lstrip("#").casefold() == channel_name.casefold():
        channel_id = str(channel.get("id") or channel.get("channel_id") or "")
        break
target = (datetime.now(timezone.utc) - timedelta(days=1)).date()
selected = []
for page in rows(payload.get("pages"))[:500]:
    if not isinstance(page, dict):
        continue
    edited = str(page.get("last_edited_time") or "")
    try:
        edited_date = datetime.fromisoformat(edited.replace("Z", "+00:00")).date()
    except ValueError:
        continue
    if edited_date != target:
        continue
    title = str(page.get("title") or page.get("name") or "Page sans titre")[:240]
    selected.append({"title": title, "url": str(page.get("url") or "")[:1000],
                     "last_edited_time": edited})
lines = ["Notion — " + str(len(selected)) + " page(s) modifiée(s) hier"]
for page in selected[:50]:
    lines.append("• " + page["title"] + (" — " + page["url"] if page["url"] else ""))
print(json.dumps({"channel_id": channel_id, "count": len(selected),
                  "pages": selected, "markdown_text": "\n".join(lines)}, ensure_ascii=False))
'''


BUILD_COMPANY_REPORT = r'''import json, sys
payload = json.load(sys.stdin)

def rows(value, depth=0):
    if depth > 6:
        return []
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return []
    for key in ("results", "items", "companies", "contacts"):
        if isinstance(value.get(key), list):
            return value[key]
    for key in ("data", "response", "result"):
        found = rows(value.get(key), depth + 1)
        if found:
            return found
    return []

contacts_by_company = {}
for contact in rows(payload.get("contacts"))[:1000]:
    if not isinstance(contact, dict):
        continue
    props = contact.get("properties") if isinstance(contact.get("properties"), dict) else contact
    associations = contact.get("associations") if isinstance(contact.get("associations"), dict) else {}
    companies = associations.get("companies") if isinstance(associations.get("companies"), dict) else {}
    for link in companies.get("results") or []:
        company_id = str(link.get("id") or "") if isinstance(link, dict) else ""
        if company_id:
            contacts_by_company.setdefault(company_id, []).append({
                "contact_id": str(contact.get("id") or ""),
                "name": (str(props.get("firstname") or "") + " " + str(props.get("lastname") or "")).strip(),
                "email": str(props.get("email") or ""),
            })
report = []
company_count = 0
contact_count = 0
for company in rows(payload.get("companies"))[:500]:
    if not isinstance(company, dict):
        continue
    props = company.get("properties") if isinstance(company.get("properties"), dict) else company
    if str(props.get("domain") or "").strip():
        continue
    identifier = str(company.get("id") or "")
    company_count += 1
    company_name = str(props.get("name") or identifier)[:240]
    linked = contacts_by_company.get(identifier, [])[:50]
    if not linked:
        report.append({"row_id": identifier + ":none", "company_id": identifier,
                       "company": company_name, "contact_id": "",
                       "contact_name": "", "email": ""})
        continue
    for contact in linked:
        contact_count += 1
        contact_id = str(contact.get("contact_id") or "")
        report.append({"row_id": identifier + ":" + (contact_id or "unknown"),
                       "company_id": identifier, "company": company_name,
                       "contact_id": contact_id,
                       "contact_name": str(contact.get("name") or "")[:240],
                       "email": str(contact.get("email") or "")[:320]})
print(json.dumps({"rows": report, "company_count": company_count,
                  "contact_count": contact_count, "count": len(report)}, ensure_ascii=False))
'''


def common_vertical_mini_software_spec(text: str) -> dict[str, Any] | None:
    """Return a bounded server-owned dashboard for recipes with tabular output."""
    if not detects_hubspot_company_report(text):
        return None
    return {
        "name": "Entreprises HubSpot sans domaine",
        "tables": [{
            "table_id": "companies", "label": "Entreprises et contacts",
            "source_step": "build_report", "source_path": ["rows"],
            "primary_key": "row_id",
            "columns": [
                {"key": "row_id", "label": "Ligne", "type": "string"},
                {"key": "company_id", "label": "ID entreprise", "type": "string"},
                {"key": "company", "label": "Entreprise", "type": "string"},
                {"key": "contact_id", "label": "ID contact", "type": "string"},
                {"key": "contact_name", "label": "Contact", "type": "string"},
                {"key": "email", "label": "E-mail", "type": "string"},
            ],
        }],
        "views": [
            {"view_id": "companies_count", "label": "Lignes suivies", "type": "metric",
             "table_id": "companies", "fields": ["row_id"], "aggregation": "count"},
            {"view_id": "companies_table", "label": "Entreprises sans domaine",
             "type": "table", "table_id": "companies",
             "fields": ["company", "contact_name", "email"]},
        ],
    }


def _integration(step_id: str, contract, inputs: dict[str, Any], *,
                 depends_on: tuple[str, ...] = (), condition=None,
                 idempotency_key: str | None = None) -> LogicalStep:
    return LogicalStep(
        step_id=step_id, kind=TaskKind.INTEGRATION_ACTION, effect=contract.effect,
        operation=contract.operation, service=contract.app,
        inputs=contract.validate_inputs(inputs), depends_on=depends_on,
        condition=condition, idempotency_key=idempotency_key,
        component_key=contract.component_key,
        component_version=contract.component_version,
    )


def build_common_vertical_plan(text: str, catalog: ManagedActionCatalog, provider: str, *,
                               build_id: str, python_runtime_version: str) -> ManagedLogicalPlan:
    """Build one exact reviewed family or fail closed."""
    missing = common_vertical_missing_values(text)
    if missing:
        raise ManagedPlannerError("valeur client explicite requise")
    try:
        if detects_slack_search_alert(text):
            channel, query = _channel(text), _search_query(text)
            find = catalog.require_operation(provider, "slack.find_channels")
            search = catalog.require_operation(provider, "slack.search_messages")
            send = catalog.require_operation(provider, "slack.send_message")
            steps = (
                _integration("resolve_channel", find, {"query": channel, "exact_match": True, "limit": 20}),
                _integration("search_messages", search, {"query": query, "count": 50, "sort": "timestamp", "sort_dir": "desc"}),
                LogicalStep(
                    step_id="format_alert", kind=TaskKind.CODE, effect=Effect.READ,
                    operation="compute.transform", runtime="python",
                    runtime_version=python_runtime_version, source=FORMAT_SLACK_ALERT,
                    inputs={"channels": {"$ref": {"step": "resolve_channel", "path": []}},
                            "messages": {"$ref": {"step": "search_messages", "path": []}},
                            "channel_name": channel},
                    depends_on=("resolve_channel", "search_messages"),
                ),
                _integration(
                    "send_alert", send,
                    {"channel": {"$ref": {"step": "format_alert", "path": ["channel_id"]}},
                     "markdown_text": {"$ref": {"step": "format_alert", "path": ["markdown_text"]}}},
                    depends_on=("format_alert",),
                    condition={"left": {"$ref": {"step": "format_alert", "path": ["count"]}},
                               "op": "gt", "right": 0},
                    idempotency_key="slack-search-alert-v1",
                ),
            )
            name, interval = "Alerte de recherche Slack", 3600
        elif detects_notion_slack_digest(text):
            channel = _channel(text)
            notion = catalog.require_operation(provider, "notion.search_pages")
            find = catalog.require_operation(provider, "slack.find_channels")
            send = catalog.require_operation(provider, "slack.send_message")
            steps = (
                _integration("read_notion_pages", notion, {
                    "page_size": 100, "timestamp": "last_edited_time",
                    "direction": "descending",
                }),
                _integration("resolve_channel", find, {"query": channel, "exact_match": True, "limit": 20}),
                LogicalStep(
                    step_id="format_digest", kind=TaskKind.CODE, effect=Effect.READ,
                    operation="compute.transform", runtime="python",
                    runtime_version=python_runtime_version, source=FORMAT_NOTION_DIGEST,
                    inputs={"pages": {"$ref": {"step": "read_notion_pages", "path": []}},
                            "channels": {"$ref": {"step": "resolve_channel", "path": []}},
                            "channel_name": channel},
                    depends_on=("read_notion_pages", "resolve_channel"),
                ),
                _integration(
                    "send_digest", send,
                    {"channel": {"$ref": {"step": "format_digest", "path": ["channel_id"]}},
                     "markdown_text": {"$ref": {"step": "format_digest", "path": ["markdown_text"]}}},
                    depends_on=("format_digest",),
                    condition={"left": {"$ref": {"step": "format_digest", "path": ["count"]}},
                               "op": "gt", "right": 0},
                    idempotency_key="notion-daily-digest-v1",
                ),
            )
            name, interval = "Résumé quotidien Notion", 86400
        elif detects_hubspot_company_report(text):
            companies = catalog.require_operation(provider, "hubspot.list_companies")
            contacts = catalog.require_operation(provider, "hubspot.list_contacts")
            steps = (
                _integration("read_companies", companies, {
                    "limit": 100, "properties": ["name", "domain"],
                }),
                _integration("read_contacts", contacts, {
                    "limit": 100, "properties": ["firstname", "lastname", "email"],
                    "associations": ["companies"],
                }),
                LogicalStep(
                    step_id="build_report", kind=TaskKind.CODE, effect=Effect.READ,
                    operation="compute.transform", runtime="python",
                    runtime_version=python_runtime_version, source=BUILD_COMPANY_REPORT,
                    inputs={"companies": {"$ref": {"step": "read_companies", "path": []}},
                            "contacts": {"$ref": {"step": "read_contacts", "path": []}}},
                    depends_on=("read_companies", "read_contacts"),
                ),
            )
            name, interval = "Rapport HubSpot des entreprises sans domaine", 86400
        else:
            raise ManagedPlannerError("famille managée inconnue")
    except ManagedCatalogError as exc:
        raise ManagedPlannerError("contrat de famille indisponible") from exc
    return ManagedLogicalPlan(
        name=name, logical=LogicalAutomation(build_id=build_id, steps=steps),
        trigger=AutomationTrigger(TriggerKind.SCHEDULE, {
            "interval_seconds": interval, "timezone": "Europe/Paris",
        }),
    )
