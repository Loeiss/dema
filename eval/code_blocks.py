"""BIBLIOTHÈQUE DE BLOCS CODE PROUVÉS — « assembler plutôt qu'écrire », au niveau du nœud Code.

58% des échecs réels (mesuré sur 248 leçons) sont des nœuds Code fragiles qui sortent du
vide ou la mauvaise donnée : agrégateur qui renvoie 0, dispatcher de source sur des champs
inventés, merge multi-source qui ne lit qu'une branche, parseur IA creux. Le modèle les
RÉÉCRIT de zéro à chaque build et rate ~1 fois sur 3 -> non-convergence.

Ici on donne au modèle des blocs Code CORRECTS-PAR-CONSTRUCTION pour ces formes récurrentes.
Ils encodent les invariants qui manquaient :
  I1  un nœud d'agrégation/combinaison LIT $input.all() (jamais .first() ni une seule branche)
  I2  on ne discrimine JAMAIS une source par hasOwnProperty de champs qu'on ne contrôle pas ;
      on lit ce qui est présent
  I3  compteurs et listes sont DÉRIVÉS des items, jamais figés à 0/[]
  I4  pour recombiner des branches, un Merge(append) — pas un dispatcher Code

Double usage :
  - injectés dans le prompt de build (le modèle assemble au lieu d'écrire) ;
  - renvoyés en FEEDBACK CIBLÉ quand un détecteur dataflow bloque un build -> la régénération
    reçoit le bloc exact à utiliser et CONVERGE, au lieu de re-tirer un nouveau bug.
"""
from __future__ import annotations

import re

# Chaque bloc : clé, mots-déclencheurs d'intention, titre, invariant visé, code JS prouvé.
BLOCKS: list[dict] = [
    {
        "key": "agg_summary",
        "keywords": ["agrég", "agreg", "synthèse", "synthese", "récap", "recap", "résumé",
                     "resume", "compt", "statis", "dashboard", "rapport", "digest",
                     "file de", "bilan", "tableau de bord", "nombre de", "combien"],
        "title": "Agréger tous les items reçus et produire un récapitulatif",
        "invariant": "lit TOUS les items, compte depuis les vrais items, garde la liste",
        "code": (
            "// AGRÉGATION : lit TOUS les items reçus (toutes branches), compte et liste.\n"
            "// Ne jamais figer un compteur à 0 ni discriminer par hasOwnProperty de champs\n"
            "// non contrôlés : on lit ce qui est présent. Adapter SEULEMENT le champ de\n"
            "// catégorie ('segment') et le seuil de score selon la demande.\n"
            "const items = $input.all().map(i => i.json).filter(j => j && Object.keys(j).length);\n"
            "let ignoresCount = 0;\n"
            "const groupes = {};        // ex: { chaud: n, tiede: n, froid: n }\n"
            "const retenus = [];        // items de la catégorie prioritaire\n"
            "for (const it of items) {\n"
            "  if (it.ignoresCount != null) ignoresCount = Math.max(ignoresCount, Number(it.ignoresCount) || 0);\n"
            "  const segment = String(it.segment ?? it.statut ?? '').toLowerCase();\n"
            "  const score = Number(it.score ?? 0);\n"
            "  const cat = segment || (score >= 70 ? 'chaud' : score >= 40 ? 'tiede' : 'froid');\n"
            "  groupes[cat] = (groupes[cat] || 0) + 1;\n"
            "  if (cat === 'chaud') retenus.push(it);\n"
            "}\n"
            "return [{ json: {\n"
            "  analyses: items.length,\n"
            "  chaudsN: groupes.chaud || 0,\n"
            "  tiedesN: (groupes.tiede || 0) + (groupes['tiède'] || 0),\n"
            "  froidsN: groupes.froid || 0,\n"
            "  ignoresCount,\n"
            "  listeChauds: retenus,\n"
            "  tousContacts: items\n"
            "} }];"
        ),
    },
    {
        "key": "multi_source_union",
        "keywords": ["fusionn", "combin", "regroup", "rassembl", "toutes les sources",
                     "multi-source", "multisource", "aplatir", "réunir", "reunir",
                     "consolid", "plusieurs branches", "chauds et"],
        "title": "Réunir plusieurs branches en un seul flux, sans perte",
        "invariant": "lit toutes les entrées, aucune branche jetée, aucun tri par champ inventé",
        "code": (
            "// UNION MULTI-SOURCE : réunit TOUTES les entrées (toutes branches) en un flux,\n"
            "// sans en jeter aucune et SANS deviner la source par ses champs. Si tu veux\n"
            "// simplement recombiner des branches, préfère un nœud Merge en mode 'append'\n"
            "// (pas de code du tout). Ce bloc sert quand une normalisation légère est utile.\n"
            "const items = $input.all().map(i => i.json).filter(Boolean);\n"
            "return items.map(j => ({ json: j }));"
        ),
    },
    {
        "key": "parse_llm",
        "keywords": ["gemini", "openai", "gpt", "mistral", "claude", "llm", "ia ",
                     "scoring", "classif", "extraire json", "parse", "analyse ia",
                     "réponse ia", "reponse ia"],
        "title": "Lire la réponse d'un modèle IA et en extraire du JSON, sans planter",
        "invariant": "lit content.parts[0].text (Gemini) / le bon champ, parse JSON sans crash",
        "code": (
            "// PARSE IA : lit la réponse d'un nœud IA (Gemini: content.parts[0].text ;\n"
            "// OpenAI: message.content ; sinon .text) et en extrait le JSON sans jamais\n"
            "// planter (fallback silencieux). Fusionne le résultat avec l'item source par\n"
            "// index pour ne pas perdre les champs métier.\n"
            "const reponses = $input.all();\n"
            "const out = [];\n"
            "for (let i = 0; i < reponses.length; i++) {\n"
            "  const j = reponses[i]?.json ?? {};\n"
            "  const raw = j?.content?.parts?.[0]?.text ?? j?.message?.content ?? j?.text ?? '';\n"
            "  let data = {};\n"
            "  try {\n"
            "    const m = String(raw).match(/\\{[\\s\\S]*\\}/);\n"
            "    data = m ? JSON.parse(m[0]) : {};\n"
            "  } catch (e) { data = {}; }\n"
            "  out.push({ json: { ...j, ...data } });\n"
            "}\n"
            "return out;"
        ),
    },
    {
        "key": "idem_storage",
        "keywords": ["sheet", "feuille", "spreadsheet", "tableur", "google sheets",
                     "drive", "google doc", "stockage", "idempot", "mémoire", "memoire",
                     "dédup", "dedup", "relance", "log", "journal", "historique",
                     "enregistr", "sauvegard", "archiv", "base de données", "crm"],
        "title": "Stockage récurrent (Sheet) — NE construis PAS le trouver-ou-créer toi-même",
        "invariant": "un seul create simple ; le système ajoute la recherche/IF/merge prouvés",
        "code": (
            "// STOCKAGE IDEMPOTENT : écris UN SEUL nœud de création SIMPLE, et RIEN d'autre :\n"
            "//   googleSheets { resource: 'spreadsheet', operation: 'create', title: '<nom>' }\n"
            "// N'AJOUTE PAS toi-même : recherche Drive, IF « existe ? », merge, nœud « Id\n"
            "// feuille », createFromText, resolver. Le système construit le motif\n"
            "// TROUVER-OU-CRÉER prouvé (recherche fileFolder par nom -> IF -> create seulement\n"
            "// si absent -> merge) de façon déterministe et testée. Chaque fois que tu l'as\n"
            "// bâti toi-même tu l'as CASSÉ (folder-create, createFromText, id de dossier/\n"
            "// fichier réutilisé comme id de Sheet -> « Bad request »).\n"
            "// Pour ÉCRIRE ensuite dans la feuille : un googleSheets 'append', avec\n"
            "//   documentId = {{ $('Feuille (id) 1').first().json.spreadsheetId }}"
        ),
    },
]

_BYKEY = {b["key"]: b for b in BLOCKS}


def relevant_blocks(ask: str, answers: str = "") -> list[dict]:
    """Blocs dont l'intention colle à la demande (>=1 mot-déclencheur)."""
    t = f"{ask} {answers}".lower()
    return [b for b in BLOCKS if any(k in t for k in b["keywords"])]


def as_prompt_block(blocks: list[dict]) -> str:
    """Section de prompt : les blocs prouvés à réutiliser tels quels."""
    if not blocks:
        return ""
    parts = ["\n\n=== BLOCS CODE PROUVÉS (réutilise-les TELS QUELS, adapte seulement les "
             "valeurs métier ; ne réécris pas la structure) ==="]
    for b in blocks:
        parts.append(f"\n# {b['title']}\n// invariant : {b['invariant']}\n{b['code']}")
    return "\n".join(parts)


_AGG_KEYS = {"analyses", "chaudsN", "tiedesN", "froidsN", "ignoresCount",
             "listeChauds", "tousContacts"}


def swap_broken_aggregator(wf: dict) -> int:
    """PATCH DÉTERMINISTE du tic le plus récurrent du générateur (4 builds sur 7) : le
    modèle injecte dans l'agrégateur un fallback halluciné vers un nœud inexistant —
    $('Précédent'), $('NomDuNoeudPrecedent'), $('HTTP Request')... La régénération
    complète ne converge pas (elle retire le tic ici et casse ailleurs : réécrire 700
    lignes = nouveau tirage de loterie). On applique le principe inverse : REMPLACER LE
    CODE DE CE SEUL NŒUD par le bloc d'agrégation prouvé, le reste du workflow reste
    bit-identique.

    Conditions strictes (contrat de sortie préservé, ~0 faux positif) :
    - nœud Code qui lit $input.all() (contexte d'agrégation) ;
    - porte une référence $('X') vers un nœud INEXISTANT (le tic) ;
    - ses clés de sortie sont un SOUS-ENSEMBLE de celles du bloc (>=4 clés signature) ->
      l'aval qui lit ces clés continue de fonctionner (le bloc les produit toutes)."""
    nodes = wf.get("nodes") or []
    valid = {n.get("name") for n in nodes}
    block = _BYKEY["agg_summary"]["code"]
    nfix = 0
    for n in nodes:
        if not (n.get("type") or "").lower().endswith(".code"):
            continue
        p = n.get("parameters") or {}
        code = str(p.get("jsCode") or p.get("code") or "")
        if "$input.all()" not in code.replace(" ", "").replace("$input.all()", "$input.all()") \
                and ".all()" not in code:
            continue
        refs = re.findall(r"\$\(['\"]([^'\"]+)['\"]\)", code)
        dangling = [r for r in refs if r not in valid]
        if not dangling:
            continue
        sig = {k for k in _AGG_KEYS if re.search(rf"\b{k}\s*:", code)}
        if len(sig) < 4:
            continue
        # clés de sortie hors contrat du bloc ? -> on s'abstient (l'aval pourrait les lire)
        outkeys = set()
        for m in re.finditer(r"json\s*:\s*\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}", code):
            for mm in re.finditer(r"(?:^|[,{]|\n)\s*['\"]?([A-Za-z_$][\w$]*)['\"]?\s*:",
                                  m.group(1)):
                outkeys.add(mm.group(1))
        if outkeys - _AGG_KEYS - {"json"}:
            continue
        p["jsCode"] = block
        p.pop("code", None)
        nfix += 1
    return nfix


def block_for_defect(msg: str, node: str = "") -> dict | None:
    """Bloc à injecter en feedback quand un défaut bloque un build : on rend au modèle le
    code EXACT à utiliser pour la forme fautive -> la régénération converge."""
    m = (msg or "").lower()
    n = (node or "").lower()
    if "agrégat" in m or "figé" in m or "hasownproperty" in m or "amont ne produit" in m:
        return _BYKEY["agg_summary"]
    # sortie d'agrégation VIDE en sandbox (« tableau vide : listeChauds ») : le nœud de
    # récap perd des items (dispatch par présence de champs, branche non comptée...) ->
    # même remède, le bloc d'agrégation prouvé. Vu 3 builds d'affilée sur le CRM réel.
    if (("tableau vide" in m or "donnée non récupérée" in m or "0 élément" in m
         or "renvoie 0" in m)
            and re.search(r"agr[ée]g|r[ée]cap|synth|compt|total|somm|list", n + " " + m)):
        return _BYKEY["agg_summary"]
    if "n'en lit qu'une" in m or "sources" in m or "branche" in m:
        return _BYKEY["multi_source_union"]
    if "gemini" in m or "parts" in m or "ia " in m:
        return _BYKEY["parse_llm"]
    # motif trouver-ou-créer cassé (le modèle a bâti la recherche/idempotence de travers)
    if any(k in m for k in ("trouver-ou", "createfromtext", "crée à chaque run",
                            "recherche mais l'opération", "id de dossier", "id de fichier",
                            "dossier drive", "nouveau sheet", "aucune mémoire",
                            "bad request", "filefolder")):
        return _BYKEY["idem_storage"]
    return None


def feedback_for_defects(defects: list[dict]) -> str:
    """Feedback ciblé : pour chaque nœud fautif d'une classe couverte par un bloc, on donne
    le bloc exact à coller. Fait CONVERGER la régénération au lieu de la laisser re-inventer."""
    seen = set()
    lines = []
    for d in defects or []:
        b = block_for_defect(d.get("msg") or "", d.get("node") or "")
        if not b or b["key"] in seen:
            continue
        seen.add(b["key"])
        lines.append(f"- Nœud « {d.get('node')} » : remplace son code par CE bloc prouvé "
                     f"({b['title']}) :\n{b['code']}")
    if not lines:
        return ""
    return ("\n\n=== CORRIGE AVEC CES BLOCS PROUVÉS (ne réécris pas ta propre version) ===\n"
            + "\n\n".join(lines))
