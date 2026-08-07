"""Closed classes for intake questions and the zero-red delivery gate."""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

import intake  # noqa: E402


def _server():
    spec = importlib.util.spec_from_file_location(
        "srv_quality", ROOT / "site" / "server.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_client_values_are_open_and_real_choices_survive():
    questions = [
        {"q": "Quelles sont les adresses des 3 sites ?",
         "opts": ["Je vais indiquer le premier lien", "Le deuxième lien",
                  "Le troisième lien"], "multi": True},
        {"q": "Quel mot-clé faut-il surveiller ?",
         "opts": ["Je préciserai plus tard", "À définir"], "multi": False},
        {"q": "À quelle fréquence faut-il lancer le suivi ?",
         "opts": ["Toutes les heures", "Chaque jour", "Chaque semaine"],
         "multi": False},
        {"q": "Dans quel tableau faut-il enregistrer les résultats ?",
         "opts": ["Créer un nouveau tableau", "Utiliser un tableau existant"],
         "multi": False},
    ]

    result = intake.normalize_question_options(questions)

    assert result[0]["opts"] == [] and result[0]["multi"] is False
    assert result[1]["opts"] == []
    assert result[2]["opts"] == questions[2]["opts"]
    assert result[3]["opts"] == questions[3]["opts"]
    assert "Je préciserai plus tard" in intake.MODIFY_Q_PROMPT
    assert "INTERDIT d'écrire l'option" in intake.MODIFY_Q_PROMPT
    assert '"opts": []' in intake.Q_JSON_PROMPT


def test_hard_red_blocks_delivery_but_oauth_and_antibot_are_confirmations():
    srv = _server()
    local = [{"node": "Départ", "status": "ok", "msg": "déclencheur"}]
    live = {"ran": True, "nodes": [
        {"node": "Gmail", "status": "needs_account", "msg": "OAuth à connecter"},
        {"node": "Source", "status": "error", "msg": "captcha anti-bot"},
    ]}
    allowed = srv._assess_delivery(local, live)
    assert allowed["deliverable"] is True
    assert len(allowed["confirmations"]) == 2
    assert allowed["hard_errors"] == []

    live["nodes"].append(
        {"node": "Transformer", "status": "error", "msg": "TypeError: x is undefined"}
    )
    blocked = srv._assess_delivery(local, live)
    assert blocked["deliverable"] is False
    assert [x["node"] for x in blocked["hard_errors"]] == ["Transformer"]


def test_missing_or_failed_bench_is_an_incident_not_a_soft_gate(monkeypatch):
    srv = _server()
    monkeypatch.delenv("N8N_API_KEY", raising=False)
    logs = []

    live = srv._live_gate({"nodes": [], "connections": {}}, logs.append)
    decision = srv._assess_delivery([], live)

    assert live["bench_incident"] is True
    assert decision["deliverable"] is False
    assert "N8N_API_KEY" in decision["bench_incident"]
    assert any("INCIDENT QUALITÉ" in line for line in logs)


def test_static_failure_and_unavailable_node_block_final_gate():
    srv = _server()
    clean_live = {"ran": True, "nodes": [{"node": "HTTP", "status": "ok"}]}
    static = [{"node": "Fusion", "status": "error", "msg": "auto-boucle"}]

    assert srv._assess_delivery([], clean_live, static)["deliverable"] is False
    unavailable = srv._assess_delivery([], clean_live, node_unavailable="nœud absent")
    assert unavailable["deliverable"] is False


def test_repeated_failure_forces_a_different_approach():
    srv = _server()
    counts = {}
    issue = [{"node": "Résumer", "status": "error", "msg": "crash logique"}]

    assert srv._escalation_directive(issue, counts) == ""
    directive = srv._escalation_directive(issue, counts)

    assert "CHANGEMENT D'APPROCHE OBLIGATOIRE" in directive
    assert "autre type de nœud" in directive


def test_front_uses_progress_watchdog_not_six_minute_total_cutoff():
    """A progressing build may exceed six minutes; credits keep their own gate."""
    source = (ROOT / "site" / "app.html").read_text(encoding="utf-8")

    assert "limit=window._isModify?240:360" not in source
    assert "stalledFor>600" in source
    assert "progressSig!==window._lastServerProgressSig" in source
    assert "cutForNoCredits(job)" in source
    assert "cutForNoCredits(d.job)" not in source


def test_server_refuses_a_revoked_n8n_key_before_serving(monkeypatch):
    srv = _server()
    monkeypatch.setenv("N8N_API_KEY", "revoked-key")
    monkeypatch.setattr(srv, "n8n_api", lambda *args, **kwargs: (
        401, {"message": "unauthorized"}
    ))

    with pytest.raises(SystemExit, match="N8N_API_KEY refusée"):
        srv._require_live_n8n_key()


def test_server_accepts_a_working_n8n_key(monkeypatch):
    srv = _server()
    monkeypatch.setenv("N8N_API_KEY", "working-key")
    monkeypatch.setattr(srv, "n8n_api", lambda *args, **kwargs: (200, {"data": []}))

    assert srv._require_live_n8n_key() is None
