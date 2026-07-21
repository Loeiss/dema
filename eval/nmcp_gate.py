"""S1.4 (plan AMELIORATIONS) — porte statique n8n-mcp, en MODE OBSERVATION.

n8n-mcp (github.com/czlonkowski/n8n-mcp, MIT) valide un workflow contre les schémas
réels de 2 175 nœuds — il attrape des classes que nos linters ne voient pas (prouvé
sur ag018 : « Operation 'larger' is not valid for type 'number' », branche false d'un
IF jamais câblée, préfixe $ manquant dans une expression).

Doctrine de déploiement (leçon écosystème : mock 73-79 % vs réel 4-8 %) :
- ce n'est PAS un remplaçant du banc d'exécution réelle, c'est une porte AVANT banc ;
- il démarre en OBSERVATION : ses erreurs sortent en sev « moyen » (inertes pour la
  cascade et le compteur prod qui ne lisent que « haut ») + journal dédié
  logs/nmcp_gate.jsonl. Promotion en bloquant SEULEMENT après mesure du taux de FP
  sur corpus.
- indisponible/timeout/absent => renvoie None, ne bloque JAMAIS le pipeline.

Install : npm install n8n-mcp dans tools/nmcp/ (171 Mo, local au VPS, pas commité).
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import time

HERE = pathlib.Path(__file__).parent
_BIN = HERE.parent / "tools" / "nmcp" / "node_modules" / "n8n-mcp" / "dist" / "mcp" / "stdio-wrapper.js"
_LOG = HERE.parent / "logs" / "nmcp_gate.jsonl"


def _rpc_validate(wf: dict, timeout_s: int = 45) -> str | None:
    """Parle MCP stdio (JSON-RPC ligne à ligne) au binaire n8n-mcp et renvoie le texte
    du résultat de validate_workflow, ou None si l'outil est indisponible."""
    if not _BIN.exists():
        return None
    try:
        p = subprocess.Popen(
            ["node", str(_BIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True,
            env={"MCP_MODE": "stdio", "LOG_LEVEL": "error",
                 "DISABLE_CONSOLE_OUTPUT": "true", "PATH": "/usr/bin:/bin"})

        def send(obj):
            p.stdin.write(json.dumps(obj) + "\n")
            p.stdin.flush()

        def read_until(id_, tmax):
            t0 = time.time()
            while time.time() - t0 < tmax:
                line = p.stdout.readline()
                if not line:
                    time.sleep(0.05)
                    continue
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    m = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if m.get("id") == id_:
                    return m
            return None

        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                         "clientInfo": {"name": "fluxo-gate", "version": "1.0"}}})
        if read_until(1, 20) is None:
            p.kill()
            return None
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
              "params": {"name": "validate_workflow",
                         "arguments": {"workflow": wf}}})
        r = read_until(2, timeout_s)
        p.kill()
        if r is None:
            return None
        content = ((r.get("result") or {}).get("content")) or []
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    except Exception:  # noqa: BLE001
        try:
            p.kill()
        except Exception:  # noqa: BLE001
            pass
        return None


def defects_from(result_text: str | None) -> list[dict] | None:
    """Convertit le résultat n8n-mcp en défauts Fluxo (PURE, testable).
    Erreurs -> sev « moyen » cls « nmcp » (observation : inerte pour la cascade).
    Warnings -> ignorés pour l'instant (trop verbeux pour une première intégration).
    None/illisible -> None (l'appelant n'ajoute rien)."""
    if not result_text:
        return None
    try:
        d = json.loads(result_text)
    except Exception:  # noqa: BLE001
        return None
    out = []
    for e in d.get("errors") or []:
        if not isinstance(e, dict):
            continue
        out.append({"sev": "moyen", "cls": "nmcp", "node": e.get("node") or "?",
                    "msg": "n8n-mcp : " + str(e.get("message") or "")[:160]})
    return out


def validate(wf: dict) -> list[dict] | None:
    """Porte complète : appel + conversion + journal d'observation. None si outil KO."""
    txt = _rpc_validate(wf)
    defects = defects_from(txt)
    if defects is None:
        return None
    try:
        _LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(_LOG, "a") as f:
            f.write(json.dumps({"t": int(time.time()),
                                "n_nodes": len(wf.get("nodes") or []),
                                "errors": [d["msg"][:120] for d in defects]},
                               ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass
    return defects
