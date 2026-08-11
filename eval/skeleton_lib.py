"""BIBLIOTHÈQUE DE SQUELETTES PROUVÉS — « assembler plutôt qu'écrire ».

Pour les intentions courantes (CRM -> score -> sheet -> email, veille presse...), au lieu
de laisser le modèle écrire 700 lignes à blanc (taux de base ~40%), on lui donne un
GRAPHE QUI S'EXÉCUTE DÉJÀ TOUT-VERT et on lui demande seulement de l'adapter à la demande
(valeurs métier). On démarre d'un truc qui tourne -> le taux de « premier coup » monte.

Un squelette n'entre ici QUE prouvé (exécuté en réel sans erreur) ET issu d'une source
explicitement curée, jamais d'un build client. Les credentials sont génériques (id vidé) :
la réconciliation au déploiement les branche sur les comptes du client.
"""
from __future__ import annotations

import json
import pathlib
import re

HERE = pathlib.Path(__file__).parent
STORE = HERE.parent / "data" / "skeletons.jsonl"


_STOP = set("les des une aux ces son ses mes tes nos vos leur leurs est sont être "
            "avec dans pour sur par que qui quoi dont mon ton notre votre the and "
            "tous tout toute toutes chaque quand alors aussi comme plus très bien "
            "fait faire veux veut want jour jours matin soir heure heures fois "
            "puis ensuite après avant depuis moi toi lui elle nous vous ils elles".split())


def _tokens(t: str) -> set:
    return {w for w in re.findall(r"[a-zàâäéèêëïîôöùûüç0-9]+", (t or "").lower())
            if len(w) > 2 and w not in _STOP}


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


def _signature(wf: dict) -> list:
    """Signature STRUCTURELLE d'un workflow : l'ensemble trié de ses types de nœuds.
    Deux builds de même signature résolvent la même forme de problème -> un seul
    squelette suffit (on évite les quasi-doublons dans la bibliothèque)."""
    return sorted({(n.get("type") or "").lower()
                   for n in (wf.get("nodes") or []) if n.get("type")})


def store_skeleton_auto(ask: str, wf: dict, max_lib: int = 40, *,
                        trusted_curated: bool = False) -> bool:
    """Promote an explicitly curated, non-customer workflow into shared skeletons.

    The default is fail-closed: customer prompts/workflows must not enter a global
    library. Benchmark/template certification callers must cross the explicit
    ``trusted_curated`` boundary after their own provenance checks.

    Garde-fous (ne jamais polluer) :
    - déduplication par SIGNATURE structurelle : une seule entrée par forme de graphe ;
    - ne JAMAIS écraser ni dupliquer un squelette curé à la main ;
    - à structure égale entre deux builds auto, on garde le PLUS SIMPLE (moins de nœuds) ;
    - graphe trop trivial (< 3 types de nœuds) ignoré ;
    - bibliothèque plafonnée (retire le plus gros squelette auto, moins réutilisable).

    Retourne True si un squelette a été ajouté/remplacé."""
    if not trusted_curated:
        return False
    sig = _signature(wf)
    if len(sig) < 3:
        return False
    STORE.parent.mkdir(exist_ok=True)
    existing = []
    if STORE.exists():
        existing = [json.loads(l) for l in STORE.read_text().splitlines() if l.strip()]
    n_new = len(wf.get("nodes") or [])
    kept = []
    for e in existing:
        e_sig = e.get("signature") or _signature(e.get("workflow") or {})
        if e_sig == sig:
            if not e.get("auto"):
                return False  # squelette manuel de même forme -> on ne touche à rien
            if n_new >= (e.get("n_nodes") or 999):
                return False  # un auto déjà là, pas plus simple -> on garde l'ancien
            continue          # nouveau plus simple -> on remplace (on saute l'ancien)
        kept.append(e)
    entry = {"intent": "auto:" + "+".join(t.split(".")[-1] for t in sig)[:80],
             "keywords": sorted(_tokens(ask)), "name": (ask or "auto")[:60],
             "n_nodes": n_new, "auto": True, "signature": sig,
             "workflow": genericize(wf)}
    kept.append(entry)
    autos = [e for e in kept if e.get("auto")]
    if len(kept) > max_lib and autos:
        drop = max(autos, key=lambda e: e.get("n_nodes") or 0)
        kept = [e for e in kept if e is not drop]
    STORE.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in kept) + "\n")
    return True


def retrieve_skeleton(ask: str, answers: str = "") -> dict | None:
    """Meilleur squelette pour la demande, ou None si aucun ne colle assez (>= 2 mots-clés)."""
    if not STORE.exists():
        return None
    q = _tokens(f"{ask} {answers}")
    a = f"{ask} {answers}".lower()
    # SERVICES nommés dans la demande : un match vaut 3 mots ordinaires (matcher
    # « hubspot » compte plus que « envoyer ») ; déclencheur : une demande récurrente
    # préfère un squelette à déclencheur réel (69/174 sont des démos manuelles).
    _SVС = ("hubspot", "stripe", "slack", "gmail", "notion", "airtable", "telegram",
            "sheets", "drive", "calendar", "agenda", "discord", "shopify", "woocommerce",
            "trello", "asana", "clickup", "typeform", "tally", "rss", "whatsapp")
    ask_svc = {s for s in _SVС if s in a}
    _recur = any(m in a for m in ("chaque", "tous les", "quotidien", "matin", "soir",
                                  "hebdo", "lundi", "daily", "every "))
    best, best_score = None, 0
    for line in STORE.read_text().splitlines():
        if not line.strip():
            continue
        e = json.loads(line)
        kw = set(e.get("keywords") or [])
        score = len(kw & q)
        sk_blob = json.dumps(e.get("workflow") or {}).lower()
        sk_svc = {s for s in _SVС if s in sk_blob}
        score += 2 * len(ask_svc & sk_svc)        # service commun : fort signal
        score -= len(sk_svc - ask_svc - {"sheets", "drive", "gmail"})  # services parasites
        if _recur and "manualtrigger" in sk_blob and "scheduletrigger" not in sk_blob:
            score -= 2                             # démo manuelle pour demande récurrente
        if score > best_score:
            best, best_score = e, score
    # seuil : >= 3 mots-clés SIGNIFIANTS (les stopwords sont déjà exclus). Vu en réel :
    # avec 2 et les stopwords, une demande de veille CRYPTO recevait le squelette CRM
    # immobilier — le mauvais PRODUIT livré proprement.
    # GARDE-FOU FLYWHEEL (diff v3 du 18/07 : 6/6 régressions routaient vers des
    # squelettes AUTO-promus aimantant leurs voisins — p22 photo Telegram servi par
    # le squelette CRM de p21). Un squelette APPRIS exige un match FORT (>= 5) ;
    # un squelette du marché certifié garde le seuil 3.
    _seuil = 7 if (best or {}).get("auto") else 3
    # GARDE ANTI-CONTAMINATION (go/no-go 18/07 : « page tarifs » injectée dans un
    # rapport de ventes) : un squelette AUTO portant une URL codée en dur que la
    # demande ne mentionne pas est écarté — son contenu est trop spécifique.
    if best and best.get("auto"):
        import re as _re
        _blob = json.dumps(best.get("workflow") or {}, ensure_ascii=False)
        _urls = _re.findall(r'https?://[^\s"\']{8,60}', _blob)
        _qtxt = f"{ask} {answers}".lower()
        if any(u.split("//")[1].split("/")[0].lower() not in _qtxt for u in _urls
               if "sslip" not in u and "api.telegram" not in u):
            best = None
    if best and best_score >= _seuil:
        best = dict(best)
        best["_score"] = best_score
        return best
    return None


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
