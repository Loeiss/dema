"""BAC À SABLE CLIENT (spec utilisateur 18/07) : tester une automatisation avec les
COMPTES DU CLIENT et ses VRAIES données, SANS RIEN ENVOYER.

Principe : les nœuds de LECTURE (CRM, feuilles, mails entrants) s'exécutent en réel
avec les credentials du client — les nœuds d'ENVOI/ÉCRITURE sont remplacés à la
volée par des CAPTEURS : un nœud Code qui enregistre exactement ce qui ALLAIT
partir (destinataire, objet, contenu composé) sans l'envoyer. Le juge évalue la
capture « comme si c'était reçu ». Rien ne reste chez le client : le workflow de
test est supprimé après l'exécution.
"""
from __future__ import annotations

import json

# (service, opérations à capturer) : tout ce qui ÉCRIT ou ENVOIE. Une opération de
# lecture (getAll, search, read) reste RÉELLE — c'est la donnée du client.
_SEND_ALL = (".slack", ".telegram", ".discord", ".emailsend",
             ".respondtowebhook")
_WRITE_OPS = ("append", "appendorupdate", "update", "create", "upsert", "send",
              "post", "upload", "move", "delete", "share", "createfromtext")
_READ_OPS = ("get", "getall", "search", "read", "lookup", "download")


def _http_post_is_read(url: str) -> bool:
    """Known APIs that express a read/search with POST rather than GET."""
    u = (url or "").lower()
    return (
        "api.notion.com/v1/search" in u
        or ("api.notion.com/v1/databases/" in u and "/query" in u)
        or ("api.hubapi.com/crm/v3/objects/" in u and u.split("?", 1)[0].endswith("/search"))
    )


def _est_envoi(n: dict) -> bool:
    t = (n.get("type") or "").lower()
    p = n.get("parameters") or {}
    if t.endswith(_SEND_ALL):
        return True
    op = str(p.get("operation") or "").lower()
    if t.endswith(".gmail"):
        # Gmail sait aussi LIRE. Sans operation, le resource message a pour défaut
        # « send » dans n8n ; les opérations explicitement lisibles restent réelles.
        return op not in _READ_OPS
    if op in _WRITE_OPS:
        return True
    if t.endswith(".httprequest"):
        method = str(p.get("method") or "GET").upper()
        if method == "POST" and _http_post_is_read(str(p.get("url") or "")):
            return False
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            return True
    return False


def sandboxifier(wf: dict) -> tuple[dict, list[str]]:
    """Copie du workflow où chaque nœud d'envoi devient un CAPTEUR (préserve nom,
    position et câblage ; l'entrée du capteur = ce qui allait partir). Renvoie
    (wf_test, noms_captures)."""
    wf = json.loads(json.dumps(wf))
    captures: list[str] = []
    for n in wf.get("nodes") or []:
        if not _est_envoi(n):
            continue
        cible = {k: v for k, v in (n.get("parameters") or {}).items()
                 if isinstance(v, (str, int, float)) and str(v)[:1] != "="}
        captures.append(n.get("name", "?"))
        n["type"] = "n8n-nodes-base.code"
        n["typeVersion"] = 2
        n.pop("credentials", None)
        n["parameters"] = {"jsCode":
            "return $input.all().map(i => ({json: {__capture: true,\n"
            "  noeud: " + json.dumps(n.get("name", "?"), ensure_ascii=False) + ",\n"
            "  cible: " + json.dumps(cible, ensure_ascii=False) + ",\n"
            "  contenu: i.json }}));"}
    return wf, captures


def extraire_captures(run_data: dict) -> list[dict]:
    """Depuis les données d'exécution n8n : ce que chaque capteur a retenu."""
    out = []
    for node, runs in (run_data or {}).items():
        for r in runs or []:
            for arr in ((r.get("data") or {}).get("main") or []):
                for it in arr or []:
                    j = (it or {}).get("json") or {}
                    if j.get("__capture"):
                        out.append({"noeud": j.get("noeud"),
                                    "cible": j.get("cible"),
                                    "contenu": json.dumps(j.get("contenu"),
                                                          ensure_ascii=False)[:800]})
    return out
