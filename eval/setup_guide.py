#!/usr/bin/env python3
"""SETUP GUIDE generator — the "très clair, détaillé et précis" brick.

For a verified workflow, produce the exact, novice-proof checklist of what the
USER (and only the user) must do: which accounts to connect, which fields to
fill, in which order — sourced from the REAL credential schemas + official docs.

Deterministic core (no LLM): detect every node needing credentials/config via
schemas.json + config_issues. Doc links resolved from the cloned n8n-docs.

Usage:
    python3 setup_guide.py outputs/<dir>/p001.json
As a library: guide(wf) -> markdown string.
"""

from __future__ import annotations

import json
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).parent
DOCS = HERE.parent / "data" / "docs" / "docs"
_SCHEMAS = json.load(open(HERE / "schemas.json"))

# human labels + auth type for common credential families
CRED_INFO = {
    "openAiApi": ("OpenAI", "clé API", "platform.openai.com → API keys → Create"),
    "anthropicApi": ("Anthropic (Claude)", "clé API", "console.anthropic.com → API Keys"),
    "googlePalmApi": ("Google Gemini", "clé API", "aistudio.google.com → Get API key"),
    "slackApi": ("Slack", "OAuth / token", "api.slack.com/apps → Create App → OAuth"),
    "telegramApi": ("Telegram", "token de bot", "@BotFather sur Telegram → /newbot"),
    "gmailOAuth2": ("Gmail", "connexion Google (OAuth)", "clic 'Se connecter avec Google' dans n8n"),
    "googleSheetsOAuth2Api": ("Google Sheets", "connexion Google (OAuth)", "clic 'Se connecter avec Google' dans n8n"),
    "googleDriveOAuth2Api": ("Google Drive", "connexion Google (OAuth)", "clic 'Se connecter avec Google' dans n8n"),
    "notionApi": ("Notion", "token d'intégration", "notion.so/my-integrations → New integration"),
    "airtableTokenApi": ("Airtable", "token personnel", "airtable.com/create/tokens"),
    "microsoftOutlookOAuth2Api": ("Outlook", "connexion Microsoft (OAuth)", "clic 'Se connecter' dans n8n"),
    "whatsAppApi": ("WhatsApp Business", "token Meta", "developers.facebook.com → WhatsApp → API Setup"),
    "httpHeaderAuth": ("Service HTTP (en-tête)", "clé/token du service", "voir la doc du service appelé"),
}


def _doc_link(node_type: str) -> str | None:
    """Find the official doc page for a node type in the cloned docs."""
    slug = node_type.split(".")[-1].lower()
    hits = list(DOCS.glob(f"integrations/builtin/*/*{slug}*/index.md")) or \
        list(DOCS.glob(f"integrations/builtin/*/*{slug}*.md"))
    if hits:
        rel = hits[0].relative_to(DOCS)
        return f"https://docs.n8n.io/{str(rel.parent if hits[0].name=='index.md' else rel)[:-3] if hits[0].name!='index.md' else rel.parent}/"
    return None


def guide(wf: dict) -> str:
    steps: list[str] = []
    seen_creds: set[str] = set()
    fills: list[str] = []

    GENERIC = ("httprequest", "webhook", "wait", "respondtowebhook", "graphql")

    def creds_actually_needed(n: dict, s: dict) -> list[str]:
        """Only the credentials this node's CONFIG really uses."""
        if n.get("credentials"):
            return list(n["credentials"].keys())
        t_ = str(n.get("type", "")).lower()
        params = n.get("parameters") or {}
        if any(g in t_ for g in GENERIC):
            auth = params.get("authentication") or "none"
            if auth == "none":
                return []
            chosen = params.get("nodeCredentialType") or params.get("genericAuthType")
            return [chosen] if chosen else []
        return s.get("credentials", [])[:1]  # service node: its primary credential

    for n in wf.get("nodes") or []:
        t = str(n.get("type", ""))
        s = _SCHEMAS.get(t) or {}
        name = n.get("name", "?")
        # 1) credentials the user must connect
        for ct in creds_actually_needed(n, s):
            if ct in seen_creds:
                continue
            seen_creds.add(ct)
            label, kind, how = CRED_INFO.get(
                ct, (ct, "identifiants du service", "voir la doc n8n du node"))
            doc = _doc_link(t)
            steps.append(
                f"**Connecter {label}** ({kind})\n"
                f"   - Où l'obtenir : {how}\n"
                f"   - Dans n8n : ouvre le node « {name} » → champ *Credential* → "
                f"*Create new* → colle/autorise.\n"
                + (f"   - Doc officielle : {doc}\n" if doc else ""))
        # 2) required params left empty (user decisions) — only those whose
        # display conditions (showWhen) match this node's actual config
        params = n.get("parameters") or {}

        def _applicable(p: dict) -> bool:
            for key, vals in (p.get("showWhen") or {}).items():
                if key.startswith("@"):
                    continue  # version conditions
                cur = params.get(key)
                if isinstance(cur, dict):
                    cur = cur.get("value")
                if cur not in (vals if isinstance(vals, list) else [vals]):
                    return False
            return True

        seen_fields: set[str] = set()
        for p in s.get("properties", []):
            if not p.get("required") or not _applicable(p):
                continue
            fk = f"{name}:{p['name']}"
            if fk in seen_fields:
                continue
            seen_fields.add(fk)
            v = params.get(p["name"])
            empty = v in (None, "") or (isinstance(v, dict) and v.get("value") in ("", None))
            if empty:
                fills.append(f"**{name}** → champ *{p.get('displayName') or p['name']}* "
                             f"(à choisir : c'est TON {p['name']})")

    md = [f"# Guide de mise en route — {wf.get('name', 'workflow')}",
          "",
          "_Le workflow est construit et vérifié. Voici les SEULES actions qui "
          "t'appartiennent (tes comptes, tes choix). Temps estimé : "
          f"{max(5, 4*len(seen_creds)+2*len(fills))} min._", ""]
    if steps:
        md.append("## 1. Connecte tes comptes (dans cet ordre)")
        for i, s_ in enumerate(steps, 1):
            md.append(f"{i}. {s_}")
    if fills:
        md.append("## 2. Renseigne tes choix")
        for f_ in fills:
            md.append(f"- {f_}")
    md.append("## 3. Active et vérifie")
    md.append("- Bouton **Activate** en haut à droite → lance un test → "
              "le badge vert confirme que tout tourne.")
    return "\n".join(md)


if __name__ == "__main__":
    wf = json.load(open(sys.argv[1]))
    print(guide(wf))
