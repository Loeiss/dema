"""The feedback map must not inflate data-flow with config/substance failures."""
from __future__ import annotations

import importlib.util
import pathlib


ROOT = pathlib.Path(__file__).parent.parent


def _coverage():
    spec = importlib.util.spec_from_file_location(
        "fluxo_coverage", ROOT / "eval" / "coverage.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_oracle_status_has_priority_over_generic_empty_words():
    coverage = _coverage()

    assert coverage._classify({
        "status": "config", "node": "Email",
        "msg": "sujet et corps de l'email vides",
    }) == "n8n_schema"
    assert coverage._classify({
        "status": "config", "node": "Sheets",
        "msg": "aucune feuille ciblée (documentId vide)",
    }) == "sheets_config"
    assert coverage._classify({
        "status": "substance", "node": "Sortie",
        "msg": "la seed brute n'est pas transformée en livrable",
    }) == "livrable_substance"
    assert coverage._classify({
        "status": "empty", "node": "Agrégat",
        "msg": "renvoie 0 élément",
    }) == "flux_donnees"
    assert coverage._classify({
        "status": "undefined", "node": "Mapper",
        "msg": "champ orderId undefined",
    }) == "flux_donnees"
    assert coverage._classify({
        "status": "error", "node": "Écrire articles dans Sheets",
        "msg": "Can not get sheet 'By ID' with a value of 'undefined'",
    }) == "sheets_config"
