"""BIBLIOTHÈQUE DE SQUELETTES PROUVÉS — « assembler plutôt qu'écrire ».

Pour les intentions courantes (CRM -> score -> sheet -> email, veille presse...), au lieu
de laisser le modèle écrire 700 lignes à blanc (taux de base ~40%), on lui donne un
GRAPHE QUI S'EXÉCUTE DÉJÀ TOUT-VERT et on lui demande seulement de l'adapter à la demande
(valeurs métier). On démarre d'un truc qui tourne -> le taux de « premier coup » monte.

Un squelette n'entre ici QUE prouvé (exécuté en réel sans erreur). Les credentials sont
génériques (id vidé) : la réconciliation au déploiement les branche sur les comptes du
client. Chaque build livré tout-vert peut enrichir la bibliothèque -> guérison partagée.
"""
from __future__ import annotations

import json
import pathlib
import re

HERE = pathlib.Path(__file__).parent
STORE = HERE.parent / "data" / "skeletons.jsonl"


def _tokens(t: str) -> set:
    return {w for w in re.findall(r"[a-zàâäéèêëïîôöùûüç0-9]+", (t or "").lower())
            if len(w) > 2}


def genericize(wf: dict) -> dict:
    """Retire ce qui est propre à un compte/instance : id de credential (garde le type
    pour la clarté de structure), id d'exécution/version. La STRUCTURE et les configs de
    nœuds restent — c'est justement ce qu'on veut réutiliser."""
    w = json.loads(json.dumps(wf))
    for n in w.get("nodes") or []:
        for ct, cv in (n.get("credentials") or {}).items():
            if isinstance(cv, dict):
                cv["id"] = ""
        # id de sheet/doc en dur -> vidé (le client a le sien ; le motif trouver-ou-créer
        # par NOM reste, lui, générique)
        p = n.get("parameters") or {}
        doc = p.get("documentId")
        if isinstance(doc, dict) and doc.get("mode") == "id" \
                and not str(doc.get("value", "")).startswith("={{"):
            doc["value"] = ""
    for k in ("id", "versionId", "meta", "pinData", "active", "tags"):
        w.pop(k, None)
    return w


def store_skeleton(intent: str, keywords: list, wf: dict, name: str = "") -> None:
    """Ajoute un squelette PROUVÉ. Dédupliqué par intent."""
    STORE.parent.mkdir(exist_ok=True)
    existing = []
    if STORE.exists():
        existing = [json.loads(l) for l in STORE.read_text().splitlines() if l.strip()]
        existing = [e for e in existing if e.get("intent") != intent]
    entry = {"intent": intent, "keywords": [k.lower() for k in keywords],
             "name": name or intent, "n_nodes": len(wf.get("nodes") or []),
             "workflow": genericize(wf)}
    existing.append(entry)
    STORE.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in existing) + "\n")


def retrieve_skeleton(ask: str, answers: str = "") -> dict | None:
    """Meilleur squelette pour la demande, ou None si aucun ne colle assez (>= 2 mots-clés)."""
    if not STORE.exists():
        return None
    q = _tokens(f"{ask} {answers}")
    best, best_score = None, 0
    for line in STORE.read_text().splitlines():
        if not line.strip():
            continue
        e = json.loads(line)
        kw = set(e.get("keywords") or [])
        score = len(kw & q)
        if score > best_score:
            best, best_score = e, score
    return best if best_score >= 2 else None


def as_skeleton_block(sk: dict) -> str:
    """Bloc de prompt : le graphe prouvé + la consigne d'adaptation (pas de réécriture)."""
    if not sk:
        return ""
    wf = sk["workflow"]
    return (
        "\n\n=== SQUELETTE PROUVÉ (CE GRAPHE S'EXÉCUTE DÉJÀ TOUT-VERT) ===\n"
        f"Intention : {sk.get('name')} — {sk.get('n_nodes')} nœuds.\n"
        "PARS DE CE GRAPHE. Garde sa STRUCTURE, ses types de nœuds, ses connexions et ses "
        "configurations de nœuds (elles sont VÉRIFIÉES). Ne change QUE les VALEURS MÉTIER "
        "pour coller à la demande : requête/filtre, prompts IA, destinataire et objet des "
        "emails, colonnes, horaire, titres. N'invente pas une autre structure si celle-ci "
        "fait le travail. Si la demande ajoute une étape, insère-la sans casser le reste.\n"
        + json.dumps(wf, ensure_ascii=False)[:45000])
