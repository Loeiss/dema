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
_NOTION_DATABASE = re.compile(
    r"(?i)base(?:\s+de\s+donn[ée]es)?\s+Notion\s+(.+?)(?=\s+et\s+|\s+puis\s+|[.,;]|$)"
)
_SHEET_FILE = re.compile(
    r"(?i)(?:feuille|classeur)(?:\s+Google\s+Sheets?)?\s+(.+?)(?=\s*,|\s+onglet\s+|\s+et\s+|[.;]|$)"
)
_SHEET_TAB = re.compile(r"(?i)onglet\s+(.+?)(?=\s+et\s+|[.,;]|$)")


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


def _match_label(pattern: re.Pattern[str], text: str, fallback: str) -> str:
    match = pattern.search(str(text or ""))
    value = match.group(1).strip(" \t\n\r'\"") if match else fallback
    return value[:80]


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


def detects_gmail_draft_review(text: str) -> bool:
    value = str(text or "").lower()
    return "gmail" in value and any(word in value for word in ("brouillon", "draft")) \
        and any(word in value for word in ("sans réponse", "sans reponse", "relance"))


def detects_hubspot_deal_digest(text: str) -> bool:
    value = str(text or "").lower()
    return "hubspot" in value and any(word in value for word in (
        "transaction", "deal", "opportunité", "opportunite",
    )) and any(word in value for word in ("ouvert", "résum", "resum", "rapport"))


def detects_notion_database_digest(text: str) -> bool:
    value = str(text or "").lower()
    return "notion" in value and "base" in value \
        and any(word in value for word in ("statut", "bloqué", "bloque", "ligne"))


def detects_slack_thread_digest(text: str) -> bool:
    value = str(text or "").lower()
    return "slack" in value and any(word in value for word in (
        "fil", "thread", "conversation",
    )) and any(word in value for word in ("sans réponse", "sans reponse", "résum", "resum"))


def detects_sheets_quality_report(text: str) -> bool:
    value = str(text or "").lower()
    return "google sheets" in value and any(word in value for word in (
        "sans email", "sans e-mail", "qualité", "qualite", "compte les lignes",
    ))


def common_vertical_required_operations(text: str) -> tuple[str, ...] | None:
    if detects_slack_search_alert(text):
        return ("slack.find_channels", "slack.search_messages", "slack.send_message")
    if detects_notion_slack_digest(text):
        return ("notion.search_pages", "slack.find_channels", "slack.send_message")
    if detects_hubspot_company_report(text):
        return ("hubspot.list_companies", "hubspot.list_contacts")
    if detects_gmail_draft_review(text):
        return ("gmail.get_profile", "gmail.list_threads", "gmail.fetch_thread", "gmail.create_draft")
    if detects_hubspot_deal_digest(text):
        return ("hubspot.list_deals",)
    if detects_notion_database_digest(text):
        return ("notion.search_pages", "notion.query_database")
    if detects_slack_thread_digest(text):
        return ("slack.find_channels", "slack.conversation_history")
    if detects_sheets_quality_report(text):
        return ("google_drive.find_files", "google_sheets.get_values")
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


NORMALIZE_GMAIL_THREAD_REFS = r'''import json, sys
payload = json.load(sys.stdin)

def rows(value, depth=0):
    if depth > 7:
        return []
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return []
    for key in ("threads", "items", "results", "messages"):
        if isinstance(value.get(key), list):
            return value[key]
    for key in ("data", "response", "result"):
        found = rows(value.get(key), depth + 1)
        if found:
            return found
    return []

refs = []
for row in rows(payload.get("threads"))[:20]:
    if not isinstance(row, dict):
        continue
    thread_id = str(row.get("id") or row.get("threadId") or row.get("thread_id") or "")
    if thread_id:
        refs.append({"thread_id": thread_id})
print(json.dumps({"threads": refs, "count": len(refs)}, ensure_ascii=False))
'''


BUILD_GMAIL_DRAFTS = r'''import json, sys
payload = json.load(sys.stdin)

def nested_rows(value, depth=0):
    if depth > 7:
        return []
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return []
    for key in ("messages", "items", "results"):
        if isinstance(value.get(key), list):
            return value[key]
    for key in ("data", "thread", "response", "result"):
        found = nested_rows(value.get(key), depth + 1)
        if found:
            return found
    return []

def header(message, wanted):
    wanted = wanted.casefold()
    headers = message.get("payload", {}).get("headers", []) if isinstance(message, dict) else []
    for row in headers if isinstance(headers, list) else []:
        if isinstance(row, dict) and str(row.get("name") or "").casefold() == wanted:
            return str(row.get("value") or "")
    return str(message.get(wanted) or message.get(wanted.replace("-", "_")) or "") if isinstance(message, dict) else ""

profile = payload.get("profile") if isinstance(payload.get("profile"), dict) else {}
own = str(profile.get("emailAddress") or profile.get("email") or "").casefold()
drafts = []
for thread in payload.get("threads") or []:
    messages = nested_rows(thread)
    if not messages:
        continue
    first, last = messages[0], messages[-1]
    sender = header(last, "from")
    if own and own in sender.casefold():
        continue
    recipient = sender
    if "<" in sender and ">" in sender:
        recipient = sender.rsplit("<", 1)[1].split(">", 1)[0]
    recipient = recipient.strip()
    if "@" not in recipient:
        continue
    subject = header(first, "subject").strip() or "Votre précédent message"
    if not subject.casefold().startswith("re:"):
        subject = "Re: " + subject
    thread_id = str(last.get("threadId") or last.get("thread_id") or last.get("id") or "")
    drafts.append({
        "thread_id": thread_id,
        "recipient_email": recipient[:320],
        "subject": subject[:240],
        "body": "Bonjour,\n\nJe me permets de revenir vers vous concernant notre précédent échange.\n\nBien cordialement,",
    })
print(json.dumps({"drafts": drafts[:20], "count": len(drafts[:20])}, ensure_ascii=False))
'''


BUILD_DEAL_DIGEST = r'''import json, sys
payload = json.load(sys.stdin)

def rows(value, depth=0):
    if depth > 7:
        return []
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return []
    for key in ("results", "items", "deals"):
        if isinstance(value.get(key), list):
            return value[key]
    for key in ("data", "response", "result"):
        found = rows(value.get(key), depth + 1)
        if found:
            return found
    return []

report, counts = [], {}
for deal in rows(payload.get("deals"))[:100]:
    if not isinstance(deal, dict):
        continue
    props = deal.get("properties") if isinstance(deal.get("properties"), dict) else deal
    closed = props.get("hs_is_closed")
    stage = str(props.get("dealstage") or "Non renseignée")
    if closed is True or str(closed).casefold() == "true" or "closed" in stage.casefold():
        continue
    amount = props.get("amount")
    try:
        amount = float(amount) if amount not in (None, "") else None
    except (TypeError, ValueError):
        amount = None
    row = {"deal_id": str(deal.get("id") or ""),
           "name": str(props.get("dealname") or "Transaction sans nom")[:240],
           "stage": stage[:160], "pipeline": str(props.get("pipeline") or "")[:160],
           "amount": amount}
    report.append(row)
    counts[stage] = counts.get(stage, 0) + 1
print(json.dumps({"rows": report, "by_stage": counts, "count": len(report)}, ensure_ascii=False))
'''


RESOLVE_NOTION_DATABASE = r'''import json, sys
payload = json.load(sys.stdin)
name = str(payload.get("name") or "").strip().casefold()

def rows(value, depth=0):
    if depth > 7:
        return []
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return []
    for key in ("results", "items", "pages", "databases"):
        if isinstance(value.get(key), list):
            return value[key]
    for key in ("data", "response", "result"):
        found = rows(value.get(key), depth + 1)
        if found:
            return found
    return []

database_id = ""
for row in rows(payload.get("search"))[:100]:
    if not isinstance(row, dict) or str(row.get("object") or "").casefold() not in ("", "database"):
        continue
    title = row.get("title") or row.get("name") or ""
    if isinstance(title, list):
        title = "".join(str(x.get("plain_text") or x.get("text", {}).get("content") or "")
                        for x in title if isinstance(x, dict))
    if name and name not in str(title).casefold():
        continue
    database_id = str(row.get("id") or row.get("database_id") or "")
    if database_id:
        break
print(json.dumps({"database_id": database_id, "found": bool(database_id)}, ensure_ascii=False))
'''


BUILD_NOTION_BLOCKED_DIGEST = r'''import json, sys
payload = json.load(sys.stdin)

def rows(value, depth=0):
    if depth > 7:
        return []
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return []
    for key in ("results", "items", "pages", "rows"):
        if isinstance(value.get(key), list):
            return value[key]
    for key in ("data", "response", "result"):
        found = rows(value.get(key), depth + 1)
        if found:
            return found
    return []

selected = []
for row in rows(payload.get("database"))[:500]:
    if not isinstance(row, dict):
        continue
    props = row.get("properties") if isinstance(row.get("properties"), dict) else row
    status_value, title = "", ""
    for key, value in props.items():
        if not isinstance(value, dict):
            continue
        if not title and isinstance(value.get("title"), list):
            title = "".join(str(x.get("plain_text") or "") for x in value["title"] if isinstance(x, dict))
        if "statut" in str(key).casefold() or "status" in str(key).casefold():
            option = value.get("status") or value.get("select") or {}
            status_value = str(option.get("name") or value.get("name") or "") if isinstance(option, dict) else str(option)
    if "bloqu" not in status_value.casefold():
        continue
    selected.append({"page_id": str(row.get("id") or ""),
                     "title": (title or "Ligne sans titre")[:240],
                     "status": status_value[:120], "url": str(row.get("url") or "")[:1000]})
print(json.dumps({"rows": selected, "count": len(selected)}, ensure_ascii=False))
'''


RESOLVE_SLACK_CHANNEL = r'''import json, sys
payload = json.load(sys.stdin)
name = str(payload.get("name") or "").lstrip("#").casefold()

def rows(value, depth=0):
    if depth > 7:
        return []
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return []
    for key in ("channels", "items", "results"):
        if isinstance(value.get(key), list):
            return value[key]
    for key in ("data", "response", "result"):
        found = rows(value.get(key), depth + 1)
        if found:
            return found
    return []

channel_id = ""
for row in rows(payload.get("channels"))[:100]:
    if isinstance(row, dict) and str(row.get("name") or "").lstrip("#").casefold() == name:
        channel_id = str(row.get("id") or row.get("channel_id") or "")
        break
print(json.dumps({"channel_id": channel_id, "found": bool(channel_id)}, ensure_ascii=False))
'''


BUILD_SLACK_THREAD_DIGEST = r'''import json, sys
payload = json.load(sys.stdin)

def rows(value, depth=0):
    if depth > 7:
        return []
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return []
    for key in ("messages", "items", "results"):
        if isinstance(value.get(key), list):
            return value[key]
    for key in ("data", "response", "result"):
        found = rows(value.get(key), depth + 1)
        if found:
            return found
    return []

report = []
for message in rows(payload.get("history"))[:100]:
    if not isinstance(message, dict) or message.get("thread_ts") not in (None, "", message.get("ts")):
        continue
    replies = message.get("reply_count", 0)
    try:
        replies = int(replies or 0)
    except (TypeError, ValueError):
        replies = 0
    if replies:
        continue
    report.append({"thread_ts": str(message.get("ts") or ""),
                   "text": str(message.get("text") or "")[:500],
                   "author": str(message.get("user") or "")[:120], "reply_count": replies})
print(json.dumps({"rows": report, "count": len(report)}, ensure_ascii=False))
'''


RESOLVE_DRIVE_SPREADSHEET = r'''import json, sys
payload = json.load(sys.stdin)

def rows(value, depth=0):
    if depth > 7:
        return []
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return []
    for key in ("files", "items", "results"):
        if isinstance(value.get(key), list):
            return value[key]
    for key in ("data", "response", "result"):
        found = rows(value.get(key), depth + 1)
        if found:
            return found
    return []

spreadsheet_id = ""
for row in rows(payload.get("files"))[:50]:
    if isinstance(row, dict):
        spreadsheet_id = str(row.get("id") or row.get("file_id") or "")
        if spreadsheet_id:
            break
print(json.dumps({"spreadsheet_id": spreadsheet_id, "found": bool(spreadsheet_id)}, ensure_ascii=False))
'''


BUILD_SHEETS_QUALITY_REPORT = r'''import json, sys
payload = json.load(sys.stdin)
values = payload.get("values")
for _ in range(7):
    if isinstance(values, list):
        break
    if not isinstance(values, dict):
        values = []
        break
    for key in ("values", "rows", "data", "response", "result"):
        if key in values:
            values = values[key]
            break
    else:
        values = []
        break
values = values if isinstance(values, list) else []
headers = [str(x).strip() for x in values[0]] if values and isinstance(values[0], list) else []
email_index = next((i for i, value in enumerate(headers) if value.casefold() in ("email", "e-mail", "courriel")), -1)
missing = []
for index, row in enumerate(values[1:], start=2):
    if not isinstance(row, list):
        continue
    email = str(row[email_index]).strip() if 0 <= email_index < len(row) else ""
    if not email:
        missing.append({"row_number": index, "reason": "E-mail manquant"})
print(json.dumps({"rows": missing, "missing_email_count": len(missing),
                  "total_rows": max(0, len(values) - 1)}, ensure_ascii=False))
'''


def common_vertical_mini_software_spec(text: str) -> dict[str, Any] | None:
    """Return a bounded server-owned dashboard for recipes with tabular output."""
    if detects_hubspot_company_report(text):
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
    if detects_gmail_draft_review(text):
        return _table_spec(
            "Brouillons Gmail préparés", "drafts", "Brouillons", "build_drafts", "drafts",
            (("thread_id", "Fil", "string"), ("recipient_email", "Destinataire", "string"),
             ("subject", "Objet", "string")),
        )
    if detects_hubspot_deal_digest(text):
        return _table_spec(
            "Transactions HubSpot ouvertes", "deals", "Transactions", "build_digest", "rows",
            (("deal_id", "ID", "string"), ("name", "Transaction", "string"),
             ("stage", "Étape", "string"), ("pipeline", "Pipeline", "string"),
             ("amount", "Montant", "number")),
        )
    if detects_notion_database_digest(text):
        return _table_spec(
            "Projets Notion bloqués", "projects", "Projets bloqués", "build_digest", "rows",
            (("page_id", "ID", "string"), ("title", "Projet", "string"),
             ("status", "Statut", "string"), ("url", "Lien", "string")),
        )
    if detects_slack_thread_digest(text):
        return _table_spec(
            "Fils Slack sans réponse", "threads", "Fils sans réponse", "build_digest", "rows",
            (("thread_ts", "Fil", "string"), ("text", "Message", "string"),
             ("author", "Auteur", "string"), ("reply_count", "Réponses", "number")),
        )
    if detects_sheets_quality_report(text):
        return _table_spec(
            "Qualité Google Sheets", "issues", "Lignes à corriger", "build_report", "rows",
            (("row_number", "Ligne", "number"), ("reason", "Problème", "string")),
        )
    return None


def _table_spec(name: str, table_id: str, table_label: str, source_step: str,
                source_path: str, columns: tuple[tuple[str, str, str], ...]) -> dict[str, Any]:
    fields = [column[0] for column in columns]
    return {
        "name": name,
        "tables": [{
            "table_id": table_id, "label": table_label,
            "source_step": source_step, "source_path": [source_path],
            "primary_key": fields[0],
            "columns": [
                {"key": key, "label": label, "type": value_type}
                for key, label, value_type in columns
            ],
        }],
        "views": [
            {"view_id": f"{table_id}_count", "label": "Nombre total", "type": "metric",
             "table_id": table_id, "fields": [fields[0]], "aggregation": "count"},
            {"view_id": f"{table_id}_table", "label": table_label, "type": "table",
             "table_id": table_id, "fields": fields[1:] or fields},
        ],
    }


def _integration(step_id: str, contract, inputs: dict[str, Any], *,
                 depends_on: tuple[str, ...] = (), condition=None,
                 foreach=None, idempotency_key: str | None = None) -> LogicalStep:
    return LogicalStep(
        step_id=step_id, kind=TaskKind.INTEGRATION_ACTION, effect=contract.effect,
        operation=contract.operation, service=contract.app,
        inputs=contract.validate_inputs(inputs), depends_on=depends_on,
        condition=condition, foreach=foreach, idempotency_key=idempotency_key,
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
        elif detects_gmail_draft_review(text):
            profile = catalog.require_operation(provider, "gmail.get_profile")
            list_threads = catalog.require_operation(provider, "gmail.list_threads")
            fetch_thread = catalog.require_operation(provider, "gmail.fetch_thread")
            create_draft = catalog.require_operation(provider, "gmail.create_draft")
            steps = (
                _integration("read_profile", profile, {}),
                _integration("list_threads", list_threads, {
                    # Full Gmail threads are verbose. Keep each sandbox input
                    # below the reviewed payload boundary; later schedules can
                    # continue with pagination.
                    "query": "-from:me older_than:2d newer_than:30d", "max_results": 5,
                }),
                LogicalStep(
                    step_id="normalize_threads", kind=TaskKind.CODE, effect=Effect.READ,
                    operation="compute.transform", runtime="python",
                    runtime_version=python_runtime_version, source=NORMALIZE_GMAIL_THREAD_REFS,
                    inputs={"threads": {"$ref": {"step": "list_threads", "path": []}}},
                    depends_on=("list_threads",),
                ),
                _integration(
                    "fetch_threads", fetch_thread,
                    {"thread_id": {"$item": {"path": ["thread_id"]}}},
                    depends_on=("normalize_threads",),
                    foreach={"items": {"$ref": {"step": "normalize_threads", "path": ["threads"]}},
                             "max_items": 5},
                ),
                LogicalStep(
                    step_id="build_drafts", kind=TaskKind.CODE, effect=Effect.READ,
                    operation="compute.transform", runtime="python",
                    runtime_version=python_runtime_version, source=BUILD_GMAIL_DRAFTS,
                    inputs={"profile": {"$ref": {"step": "read_profile", "path": []}},
                            "threads": {"$ref": {"step": "fetch_threads", "path": []}}},
                    depends_on=("read_profile", "fetch_threads"),
                ),
                _integration(
                    "create_drafts", create_draft,
                    {"thread_id": {"$item": {"path": ["thread_id"]}},
                     "recipient_email": {"$item": {"path": ["recipient_email"]}},
                     "subject": {"$item": {"path": ["subject"]}},
                     "body": {"$item": {"path": ["body"]}}},
                    depends_on=("build_drafts",),
                    foreach={"items": {"$ref": {"step": "build_drafts", "path": ["drafts"]}},
                             "max_items": 20},
                    idempotency_key="gmail-unanswered-drafts-v1",
                ),
            )
            name, interval = "Brouillons Gmail de relance", 86400
        elif detects_hubspot_deal_digest(text):
            deals = catalog.require_operation(provider, "hubspot.list_deals")
            steps = (
                _integration("read_deals", deals, {
                    "limit": 100,
                    "properties": ["dealname", "dealstage", "pipeline", "amount", "hs_is_closed"],
                }),
                LogicalStep(
                    step_id="build_digest", kind=TaskKind.CODE, effect=Effect.READ,
                    operation="compute.transform", runtime="python",
                    runtime_version=python_runtime_version, source=BUILD_DEAL_DIGEST,
                    inputs={"deals": {"$ref": {"step": "read_deals", "path": []}}},
                    depends_on=("read_deals",),
                ),
            )
            name, interval = "Résumé HubSpot des transactions ouvertes", 86400
        elif detects_notion_database_digest(text):
            database_name = _match_label(_NOTION_DATABASE, text, "Projets")
            search = catalog.require_operation(provider, "notion.search_pages")
            query = catalog.require_operation(provider, "notion.query_database")
            steps = (
                _integration("search_database", search, {"query": database_name, "page_size": 50}),
                LogicalStep(
                    step_id="resolve_database", kind=TaskKind.CODE, effect=Effect.READ,
                    operation="compute.transform", runtime="python",
                    runtime_version=python_runtime_version, source=RESOLVE_NOTION_DATABASE,
                    inputs={"search": {"$ref": {"step": "search_database", "path": []}},
                            "name": database_name}, depends_on=("search_database",),
                ),
                _integration(
                    "query_database", query,
                    {"database_id": {"$ref": {"step": "resolve_database", "path": ["database_id"]}},
                     "page_size": 100},
                    depends_on=("resolve_database",),
                    condition={"left": {"$ref": {"step": "resolve_database", "path": ["found"]}},
                               "op": "eq", "right": True},
                ),
                LogicalStep(
                    step_id="build_digest", kind=TaskKind.CODE, effect=Effect.READ,
                    operation="compute.transform", runtime="python",
                    runtime_version=python_runtime_version, source=BUILD_NOTION_BLOCKED_DIGEST,
                    inputs={"database": {"$ref": {"step": "query_database", "path": []}}},
                    depends_on=("query_database",),
                ),
            )
            name, interval = "Résumé Notion des projets bloqués", 604800
        elif detects_slack_thread_digest(text):
            channel = _channel(text) or "support"
            find = catalog.require_operation(provider, "slack.find_channels")
            history = catalog.require_operation(provider, "slack.conversation_history")
            steps = (
                _integration("find_channel", find, {"query": channel, "exact_match": True, "limit": 20}),
                LogicalStep(
                    step_id="resolve_channel", kind=TaskKind.CODE, effect=Effect.READ,
                    operation="compute.transform", runtime="python",
                    runtime_version=python_runtime_version, source=RESOLVE_SLACK_CHANNEL,
                    inputs={"channels": {"$ref": {"step": "find_channel", "path": []}},
                            "name": channel}, depends_on=("find_channel",),
                ),
                _integration(
                    "read_history", history,
                    {"channel": {"$ref": {"step": "resolve_channel", "path": ["channel_id"]}},
                     "limit": 100}, depends_on=("resolve_channel",),
                    condition={"left": {"$ref": {"step": "resolve_channel", "path": ["found"]}},
                               "op": "eq", "right": True},
                ),
                LogicalStep(
                    step_id="build_digest", kind=TaskKind.CODE, effect=Effect.READ,
                    operation="compute.transform", runtime="python",
                    runtime_version=python_runtime_version, source=BUILD_SLACK_THREAD_DIGEST,
                    inputs={"history": {"$ref": {"step": "read_history", "path": []}}},
                    depends_on=("read_history",),
                ),
            )
            name, interval = "Résumé Slack des fils sans réponse", 7200
        elif detects_sheets_quality_report(text):
            spreadsheet_name = _match_label(_SHEET_FILE, text, "test-sheet")
            sheet_name = _match_label(_SHEET_TAB, text, "Commandes")
            find = catalog.require_operation(provider, "google_drive.find_files")
            values = catalog.require_operation(provider, "google_sheets.get_values")
            steps = (
                _integration("find_spreadsheet", find, {
                    "q": f"name = '{spreadsheet_name}' and mimeType = 'application/vnd.google-apps.spreadsheet' and trashed = false",
                    "pageSize": 10,
                }),
                LogicalStep(
                    step_id="resolve_spreadsheet", kind=TaskKind.CODE, effect=Effect.READ,
                    operation="compute.transform", runtime="python",
                    runtime_version=python_runtime_version, source=RESOLVE_DRIVE_SPREADSHEET,
                    inputs={"files": {"$ref": {"step": "find_spreadsheet", "path": []}}},
                    depends_on=("find_spreadsheet",),
                ),
                _integration(
                    "read_values", values,
                    {"spreadsheet_id": {"$ref": {"step": "resolve_spreadsheet", "path": ["spreadsheet_id"]}},
                     "range": f"'{sheet_name}'!A:ZZ"}, depends_on=("resolve_spreadsheet",),
                    condition={"left": {"$ref": {"step": "resolve_spreadsheet", "path": ["found"]}},
                               "op": "eq", "right": True},
                ),
                LogicalStep(
                    step_id="build_report", kind=TaskKind.CODE, effect=Effect.READ,
                    operation="compute.transform", runtime="python",
                    runtime_version=python_runtime_version, source=BUILD_SHEETS_QUALITY_REPORT,
                    inputs={"values": {"$ref": {"step": "read_values", "path": []}}},
                    depends_on=("read_values",),
                ),
            )
            name, interval = "Rapport qualité Google Sheets", 86400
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
