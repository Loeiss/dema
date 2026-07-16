"""Barrière SYNTAXE JS — le code d'un nœud Code doit PARSER avant de partir en prod.

Vu en campagne (p16) : le modèle écrit `'aujourd'hui'` dans une chaîne à quotes simples ;
l'apostrophe française casse la chaîne -> SyntaxError « Unexpected identifier 'hui' » à
l'EXÉCUTION seulement. La sandbox et la barrière live l'attrapent, mais ne savent pas le
RÉPARER : le patch régénère au lieu d'échapper un caractère.

Ici : détection déterministe (node --check, le vrai parseur V8 — zéro faux positif sur le
JS moderne, `?.` compris) + réparation GARDÉE PAR VÉRIFICATION pour la classe apostrophe
(on n'écrit que si le code invalide DEVIENT valide). Sans binaire node : on ne devine
jamais, tout renvoie « rien à signaler ».
"""
from __future__ import annotations

import pathlib
import re
import shutil
import subprocess
import tempfile

_NODE = shutil.which("node")


def _code_of(n: dict) -> tuple[str | None, str]:
    """(clé, code) du nœud Code, ou (None, '')."""
    p = n.get("parameters") or {}
    for key in ("jsCode", "code"):
        if isinstance(p.get(key), str):
            return key, p[key]
    return None, ""


def js_syntax_error(code: str) -> str | None:
    """Erreur de syntaxe du code d'un nœud Code n8n, ou None si valide / invérifiable.

    n8n exécute ce code DANS une fonction async : `return` et `await` au niveau haut y
    sont légaux -> on vérifie dans la même enveloppe (sinon faux positifs garantis).
    """
    if not _NODE or not (code or "").strip():
        return None
    wrapped = "async function __fluxo_wrap(){\n" + code + "\n}"
    path = ""
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(wrapped)
            path = f.name
        r = subprocess.run([_NODE, "--check", path],
                           capture_output=True, text=True, timeout=10)
        if r.returncode == 0:
            return None
        lines = (r.stderr or "").strip().splitlines()
        loc = ""
        m = re.match(r".*\.js:(\d+)", lines[0]) if lines else None
        if m:
            loc = f"ligne {max(1, int(m.group(1)) - 1)} : "   # -1 : l'enveloppe
        msg = next((l.strip() for l in lines if "Error" in l), "erreur de syntaxe")
        return loc + msg
    except Exception:  # noqa: BLE001
        return None    # binaire absent / timeout : on ne devine pas
    finally:
        if path:
            try:
                pathlib.Path(path).unlink()
            except Exception:  # noqa: BLE001
                pass


def js_syntax_defects(wf: dict) -> list[dict]:
    """Défauts prod_lint (sev haut) : un nœud Code dont le JS ne parse pas plantera
    à coup sûr — c'est un verrou de livraison, jamais une nuance."""
    out = []
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".code"):
            continue
        _, code = _code_of(n)
        err = js_syntax_error(code)
        if err:
            out.append({"sev": "haut", "cls": "js_syntax", "node": n.get("name", "?"),
                        "msg": f"code JS invalide ({err}) -> le nœud plante à "
                               "l'exécution, corriger la syntaxe"})
    return out


# lettre'lettre : apostrophe de contraction française dans une chaîne à quotes simples.
# Après réparation le caractère précédent est « \ » (pas une lettre) -> idempotent.
_APO = re.compile(r"([A-Za-zÀ-ÖØ-öø-ÿœŒ])'([A-Za-zÀ-ÖØ-öø-ÿœŒ])")


def fix_js_apostrophes(wf: dict) -> int:
    """Échappe les apostrophes françaises qui cassent une chaîne JS ('aujourd'hui' ->
    'aujourd\\'hui'). GARDÉ PAR VÉRIFICATION : on ne touche un nœud QUE si son code est
    invalide ET devient valide après échappement — zéro faux positif par construction
    (un code valide n'est jamais lu, une erreur d'une autre nature est laissée au patch
    avec le message exact du parseur)."""
    if not _NODE:
        return 0
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".code"):
            continue
        key, code = _code_of(n)
        if not key or not code or js_syntax_error(code) is None:
            continue
        cand = _APO.sub(r"\1\\'\2", code)
        if cand != code and js_syntax_error(cand) is None:
            n["parameters"][key] = cand
            nfix += 1
    return nfix
