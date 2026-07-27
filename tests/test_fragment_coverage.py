import pathlib
import sys


HERE = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(HERE / "eval"))

import composer
from fragment_miner import service_tags


def test_http_credential_is_indexed_as_its_named_service():
    """Shopify often arrives as an HTTP node, not a native ``.shopify`` type."""
    fragment = [{
        "name": "Lire commandes",
        "type": "n8n-nodes-base.httpRequest",
        "parameters": {
            "url": "=https://{{ $json.shop }}.myshopify.com/admin/api/orders.json",
            "nodeCredentialType": "shopifyApi",
        },
    }]
    assert service_tags(fragment) == ("shopify",)


def test_catalogue_keeps_required_service_fragment_outside_top_k(monkeypatch):
    """A Shopify fragment remains selectable even in a large unrelated catalogue."""
    catalog = {
        f"generic_{index}": {
            "categorie": "TRANSFORM", "desc": "crm relance client suivi",
            "nodes": [f"Étape {index}"], "services": (),
        }
        for index in range(8)
    }
    catalog["shopify_orders"] = {
        "categorie": "SOURCE", "desc": "lecture certifiée des commandes",
        "nodes": ["Lire commandes"], "services": ("shopify",),
    }
    monkeypatch.setattr(composer, "catalogue", lambda: catalog)

    selected = composer.catalogue_pertinent("Analyse une commande Shopify", k=2)
    assert "shopify_orders" in selected


def test_legacy_curated_fragment_gets_a_service_tag():
    """The pre-existing certified Slack fragment must remain discoverable too."""
    composer._CAT_CACHE = None
    assert "slack" in composer.catalogue()["notif_slack"]["services"]
