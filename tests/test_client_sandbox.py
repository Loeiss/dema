"""The client dry-run reads real data and captures only side effects."""
from __future__ import annotations

import pathlib
import sys


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

from sandbox import sandboxifier  # noqa: E402


def _node(name: str, node_type: str, parameters: dict) -> dict:
    return {"id": name, "name": name, "type": node_type,
            "typeVersion": 1, "position": [0, 0], "parameters": parameters}


def test_post_searches_stay_real_but_http_writes_are_captured():
    wf = {"nodes": [
        _node("Notion search", "n8n-nodes-base.httpRequest",
              {"method": "POST", "url": "https://api.notion.com/v1/search"}),
        _node("Notion query", "n8n-nodes-base.httpRequest",
              {"method": "POST", "url": "https://api.notion.com/v1/databases/abc/query"}),
        _node("HubSpot search", "n8n-nodes-base.httpRequest",
              {"method": "POST", "url": "https://api.hubapi.com/crm/v3/objects/contacts/search"}),
        _node("Notion create", "n8n-nodes-base.httpRequest",
              {"method": "POST", "url": "https://api.notion.com/v1/pages"}),
    ], "connections": {}}

    dry, captures = sandboxifier(wf)
    by_name = {n["name"]: n for n in dry["nodes"]}

    assert by_name["Notion search"]["type"] == "n8n-nodes-base.httpRequest"
    assert by_name["Notion query"]["type"] == "n8n-nodes-base.httpRequest"
    assert by_name["HubSpot search"]["type"] == "n8n-nodes-base.httpRequest"
    assert by_name["Notion create"]["type"] == "n8n-nodes-base.code"
    assert captures == ["Notion create"]


def test_gmail_reads_stay_real_and_sends_are_captured():
    wf = {"nodes": [
        _node("Lire Gmail", "n8n-nodes-base.gmail",
              {"resource": "message", "operation": "getAll"}),
        _node("Envoyer Gmail", "n8n-nodes-base.gmail",
              {"resource": "message", "operation": "send"}),
    ], "connections": {}}

    dry, captures = sandboxifier(wf)
    by_name = {n["name"]: n for n in dry["nodes"]}

    assert by_name["Lire Gmail"]["type"] == "n8n-nodes-base.gmail"
    assert by_name["Envoyer Gmail"]["type"] == "n8n-nodes-base.code"
    assert captures == ["Envoyer Gmail"]
