"""Analyse de FLUX DE DONNÉES (statique) : détecte les CLÉS LUES qu'aucun nœud amont
ne produit -> branches mortes / récap toujours vide.

Classe de bug SILENCIEUX invisible au contrôleur de motifs (chaque nœud est valide
isolément) ET à l'exécution (produit une sortie valide-mais-vide, sans erreur). Vue en
réel sur un build CRM : un nœud d'agrégation testant hasOwnProperty('statut' / 'properties'
/ 'id') sur des items DÉJÀ reshapés qui ne portent plus ces clés -> 0 contact retenu,
email de synthèse toujours vide, tout vert.

PRÉCISION AVANT TOUT (l'auteur déteste les faux positifs). Invariant dur : on ne signale
une clé morte que si l'ensemble des clés d'entrée du nœud est PROUVÉ COMPLET — c.-à-d. que
TOUT l'amont a été résolu (nœuds Code qui réinitialisent la forme, spreads dont on connaît
l'origine). Au moindre doute — nœud opaque (HTTP/Sheets/Gmail/LLM...) dont la forme atteint
le nœud sans reshape, spread non résolu, clé dynamique (Object.assign, obj[var]=) — la
sortie est marquée INCONNUE et on S'ABSTIENT. Zéro faux positif par construction : on rate
certains cas, jamais l'inverse.

v1 : on ne flague QUE les clés testées via hasOwnProperty('K') (signal fort d'un
aiguillage de branche). Les lectures défensives (json.x || défaut) ne sont pas flaguées.
"""
from __future__ import annotations

import json
import re

# Nœuds dont la forme de sortie est INCONNUE (schéma externe / arbitraire).
_OPAQUE = (".httprequest", ".googlesheets", ".gmail", ".hubspot", ".googledrive",
           ".notion", ".airtable", ".slack", ".telegram", ".stripe", ".quickbooks",
           ".googlegemini", ".openai", ".googlecalendar", ".googledocs",
           ".rssfeedread", ".webhook", ".set", ".htmlextract", ".xml", ".spreadsheetfile",
           ".executeworkflow", ".httprequesttool")
# Nœuds qui ne changent PAS la forme : la sortie = l'union des entrées.
_PASSTHROUGH = (".if", ".filter", ".merge", ".noop", ".switch", ".sort", ".limit")


def _balanced(s: str, i: int) -> tuple[str, int]:
    """Contenu entre l'accolade ouvrante à l'index i et sa fermante ; (contenu, index_fin)."""
    depth = 0
    j = i
    n = len(s)
    while j < n:
        c = s[j]
        if c in "{[(":
            depth += 1
        elif c in "}])":
            depth -= 1
            if depth == 0:
                return s[i + 1:j], j
        j += 1
    return s[i + 1:], n


def _json_blocks(code: str) -> list[tuple[str, int]]:
    """(contenu, index de l'accolade ouvrante) des objets `json: { ... }`."""
    out = []
    for m in re.finditer(r"json\s*:\s*\{", code):
        idx = m.end() - 1
        block, _ = _balanced(code, idx)
        out.append((block, idx))
    return out


def _top_keys(block: str) -> tuple[set, list, bool]:
    """(clés littérales de 1er niveau, variables spreadées `...x`, dynamique?).
    Dynamique = clé calculée `[x]:` ou construction non littérale -> forme incalculable."""
    keys: set = set()
    spreads: list = []
    depth = 0
    seg_start = 0
    segs = []
    for i, ch in enumerate(block):
        if ch in "{[(":
            depth += 1
        elif ch in "}])":
            depth -= 1
        elif ch == "," and depth == 0:
            segs.append(block[seg_start:i])
            seg_start = i + 1
    segs.append(block[seg_start:])
    for s in segs:
        s = s.strip()
        if not s:
            continue
        if s.startswith("..."):
            spreads.append(s[3:].strip())
            continue
        mkey = re.match(r"""^['"]?([A-Za-z_$][\w$]*)['"]?\s*:""", s)
        if mkey:
            keys.add(mkey.group(1))
            continue
        if re.match(r"^\[", s):        # clé calculée [expr]: -> dynamique
            return keys, spreads, True
        msh = re.match(r"^([A-Za-z_$][\w$]*)$", s)   # raccourci { foo }
        if msh:
            keys.add(msh.group(1))
    return keys, spreads, False


def _read_expr_back(code: str, end: int) -> str:
    """Lit une expression postfixe (identifiant + chaîne .x()/[..]/'..') se terminant juste
    avant `end`, en remontant. Gère parenthèses/quotes équilibrées."""
    j = end - 1
    depth = 0
    instr = None
    while j >= 0:
        c = code[j]
        if instr:
            if c == instr and (j == 0 or code[j - 1] != "\\"):
                instr = None
            j -= 1
            continue
        if c in "'\"`":
            instr = c
            j -= 1
            continue
        if c in ")]}":
            depth += 1
        elif c in "([{":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and not (c.isalnum() or c in "_$."):
            break
        j -= 1
    return code[j + 1:end].strip()


class _Resolver:
    """Résout, dans le code d'UN nœud, les origines de variables -> ensembles de clés.
    pred_keys = clés de l'item d'entrée ($input) ; node_out(name) = sortie d'un nœud nommé.
    Toute résolution incertaine renvoie None (inconnu). Les variables de boucle/map sont
    résolues PAR POSITION (portée locale) car un même nom (ex : `i`) peut coiffer plusieurs
    tableaux différents."""

    def __init__(self, code: str, pred_keys, node_out):
        self.code = code
        self.pred = pred_keys              # frozenset | None : clés de $input
        self.node_out = node_out           # fn(name)->frozenset|None
        # affectations simples  X = RHS ;  (une var initialisée `[]`/`{}` puis réassignée à
        # une vraie source -> on garde la source non-triviale, pas l'init)
        _trivial = re.compile(r"^(\[\s*\]|\{\s*\}|''|\"\"|``|0|null|undefined|"
                              r"new\s+(Set|Map|Date)\(\))$")
        self.assign: dict = {}
        for m in re.finditer(r"(?:^|[;{]|\bconst\b|\blet\b|\bvar\b)\s*(\w+)\s*=\s*([^;]+)", code):
            v, rhs = m.group(1), m.group(2).strip()
            if v not in self.assign or (_trivial.match(self.assign[v]) and not _trivial.match(rhs)):
                self.assign[v] = rhs
        # tableaux construits par push  X.push(
        self.push_arrays: dict = {}
        for m in re.finditer(r"(\w+)\.push\s*\(", code):
            self.push_arrays.setdefault(m.group(1), []).append(m.end())
        # LIAISONS de boucle/map, avec position : (var, array_expr, start)
        self.bindings: list = []
        for m in re.finditer(r"for\s*\(\s*(?:const|let|var)\s+(\w+)\s+of\s+", code):
            arr = _read_expr_fwd(code, m.end())
            self.bindings.append((m.group(1), arr, m.start()))
        for m in re.finditer(r"\.(?:map|forEach|filter)\s*\(\s*\(?\s*(\w+)\b", code):
            rcv = _read_expr_back(code, m.start())
            self.bindings.append((m.group(1), rcv, m.start()))

    def _local_array(self, var: str, pos: int):
        """Tableau coiffant `var` le plus proche AVANT `pos` (portée locale)."""
        best, best_start = None, -1
        for v, arr, start in self.bindings:
            if v == var and start < pos and start > best_start:
                best, best_start = arr, start
        return best

    # -- clés de l'item d'un tableau (array expr) -> frozenset|None
    def elem_keys(self, expr: str, pos: int, depth=0):
        if depth > 10:
            return None
        expr = expr.strip()
        if re.match(r"^\$input\b", expr):
            return self.pred
        mnode = re.match(r"^\$\(\s*['\"]([^'\"]+)['\"]\s*\)", expr)
        if mnode:
            return self.node_out(mnode.group(1))
        mvar = re.match(r"^(\w+)$", expr)
        if mvar:
            v = mvar.group(1)
            if v in self.push_arrays:
                return self._push_keys(v, depth)
            if v in self.assign:
                return self.elem_keys(self.assign[v], pos, depth + 1)
            return None
        mchain = re.match(r"^(.+?)\.(?:filter|slice|concat|sort|reverse)\s*\(", expr)
        if mchain:
            return self.elem_keys(mchain.group(1), pos, depth + 1)
        return None

    def _push_keys(self, arrvar: str, depth: int):
        total: set = set()
        for pos in self.push_arrays.get(arrvar, []):
            seg = self.code[pos:pos + 600]
            jm = re.search(r"json\s*:\s*\{", seg)
            if not jm:
                return None
            block, _ = _balanced(seg, jm.end() - 1)
            keys, spreads, dyn = _top_keys(block)
            if dyn:
                return None
            total |= keys
            for sv in spreads:
                sk = self.obj_keys(sv, pos + jm.end(), depth + 1)
                if sk is None:
                    return None
                total |= sk
        return frozenset(total)

    # -- clés d'un OBJET json (expr) au point `pos` -> frozenset|None
    def obj_keys(self, expr: str, pos: int, depth=0):
        if depth > 10:
            return None
        expr = expr.strip().rstrip(";")
        # V.json  ->  élément du tableau qui coiffe V à cette position
        m = re.match(r"^(\w+)\??\.json$", expr)
        if m:
            v = m.group(1)
            arr = self._local_array(v, pos)
            if arr is not None:
                return self.elem_keys(arr, pos, depth + 1)
            if v in self.assign:
                rhs = self.assign[v]
                base = rhs if rhs.endswith(".json") else rhs + ".json"
                return self.obj_keys(base, pos, depth + 1)
            return None
        # X[idx].json  ->  élément de X
        m = re.match(r"^([\w$]+)\s*\[[^\]]*\]\??\.json$", expr)
        if m:
            return self.elem_keys(m.group(1), pos, depth + 1)
        # $('X').first()/.last()/.item.json
        m = re.match(r"^\$\(\s*['\"]([^'\"]+)['\"]\s*\)(?:\.(?:first|last|item)\(?\)?)?\.json$",
                     expr)
        if m:
            return self.node_out(m.group(1))
        if re.match(r"^\$input(?:\.(?:first|last|item)\(?\)?)?\.json$", expr):
            return self.pred
        if re.match(r"^\$json$", expr):
            return self.pred
        # littéral { ... }
        if expr.startswith("{"):
            block, _ = _balanced(expr, 0)
            keys, spreads, dyn = _top_keys(block)
            if dyn:
                return None
            total = set(keys)
            for sv in spreads:
                sk = self.obj_keys(sv, pos, depth + 1)
                if sk is None:
                    return None
                total |= sk
            return frozenset(total)
        # variable simple  ->  boucle locale, sinon affectation
        m = re.match(r"^(\w+)$", expr)
        if m:
            v = m.group(1)
            arr = self._local_array(v, pos)
            if arr is not None:
                return self.elem_keys(arr, pos, depth + 1)
            if v in self.assign:
                rhs = re.sub(r"\?\?\s*\{\s*\}\s*$", "", self.assign[v]).strip()
                if rhs and rhs != expr:
                    return self.obj_keys(rhs, pos, depth + 1)
            return None
        return None


def _read_expr_fwd(code: str, i: int) -> str:
    """Lit une expression postfixe à partir de l'index i (parenthèses/quotes équilibrées)."""
    n = len(code)
    j = i
    while j < n and code[j].isspace():
        j += 1
    start = j
    depth = 0
    instr = None
    while j < n:
        c = code[j]
        if instr:
            if c == instr and code[j - 1] != "\\":
                instr = None
            j += 1
            continue
        if c in "'\"`":
            instr = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and c in " \t\n,;=>&|?":
            break
        j += 1
    return code[start:j].strip()


def _code_out(code: str, pred_keys, node_out):
    """Sortie d'un nœud Code : frozenset des clés de 1er niveau, ou None si incalculable.

    INVARIANT DUR 'connu = COMPLET' : si UN seul chemin de sortie n'est pas introspectable,
    on renvoie None (inconnu) plutôt qu'un ensemble partiel. Sinon un aval croirait à tort
    qu'une clé est absente (faux positif). Cas forcés à None :
      - Object.assign / clé calculée [x]: (forme dynamique) ;
      - `json:` suivi d'autre chose qu'un littéral `{` (ex: `json: obj` variable) -> on ne
        voit pas les clés de cet objet ;
      - un `return` qui ne construit pas explicitement d'objet json littéral (ex:
        `return maVar;` d'une variable qu'on n'a pas tracée) alors que le nœud EST censé
        remodeler (présence d'au moins un `json: {`)."""
    if re.search(r"Object\.assign|Object\.fromEntries|\[[^\]]+\]\s*:", code):
        return None
    if re.search(r"json\s*:\s*(?!\{)\S", code):     # json: <non-littéral> -> clés invisibles
        return None
    blocks = _json_blocks(code)
    if not blocks:
        return pred_keys           # passe l'entrée telle quelle (return $input.all(), etc.)
    r = _Resolver(code, pred_keys, node_out)
    total: set = set()
    for block, idx in blocks:
        keys, spreads, dyn = _top_keys(block)
        if dyn:
            return None
        total |= keys
        for sv in spreads:
            sk = r.obj_keys(sv, idx)
            if sk is None:
                return None
            total |= sk
    return frozenset(total)


def _preds(wf: dict, target: str) -> list:
    out = []
    for src, cc in (wf.get("connections") or {}).items():
        for o in (cc.get("main") or []):
            for link in (o or []):
                if link and link.get("node") == target:
                    out.append(src)
    return out


def output_keys(wf: dict) -> dict:
    """Pour chaque nœud : frozenset des clés de sortie de 1er niveau, ou None (inconnu)."""
    nodes = {n.get("name"): n for n in wf.get("nodes") or []}
    memo: dict = {}
    stack: set = set()

    def out(name):
        if name in memo:
            return memo[name]
        if name in stack:
            return None                 # cycle -> inconnu
        stack.add(name)
        res = _compute(name)
        stack.discard(name)
        memo[name] = res
        return res

    def _pred_union(name):
        ps = _preds(wf, name)
        if not ps:
            return frozenset()
        acc: set = set()
        for p in ps:
            k = out(p)
            if k is None:
                return None
            acc |= k
        return frozenset(acc)

    def _compute(name):
        n = nodes.get(name)
        if not n:
            return None
        t = (n.get("type") or "").lower()
        if any(t.endswith(s) for s in _OPAQUE):
            return None
        if t.endswith("trigger") or t.endswith(".cron"):
            return None
        if any(t.endswith(s) for s in _PASSTHROUGH):
            return _pred_union(name)
        if t.endswith(".code"):
            code = str((n.get("parameters") or {}).get("jsCode")
                       or (n.get("parameters") or {}).get("code") or "")
            return _code_out(code, _pred_union(name), out)
        return None

    return {nm: out(nm) for nm in nodes}


def dead_reads(wf: dict) -> list[dict]:
    """Défauts 'clé morte' : un nœud Code teste hasOwnProperty('K') sur son item d'entrée
    alors qu'AUCUN nœud amont ne produit K (entrée prouvée complète) -> branche morte."""
    out: list[dict] = []
    outs = output_keys(wf)
    nodes = {n.get("name"): n for n in wf.get("nodes") or []}
    for name, n in nodes.items():
        t = (n.get("type") or "").lower()
        if not t.endswith(".code"):
            continue
        code = str((n.get("parameters") or {}).get("jsCode")
                   or (n.get("parameters") or {}).get("code") or "")
        ps = _preds(wf, name)
        if not ps:
            continue
        inkeys: set = set()
        complete = True
        for p in ps:
            k = outs.get(p)
            if k is None:
                complete = False
                break
            inkeys |= k
        if not complete:
            continue
        # variables reliées à l'ITEM D'ENTRÉE (on ne teste hasOwnProperty que sur elles)
        r = _Resolver(code, frozenset(inkeys), lambda _n: None)
        input_vars = {"$json"}
        for v, rhs in r.assign.items():
            rr = re.sub(r"\?\?.*$", "", rhs).strip()
            if re.match(r"^\$json$", rr) or re.match(
                    r"^\$input(\.(first|last|item)\(?\)?)?\.json$", rr):
                input_vars.add(v)
            m = re.match(r"^(\w+)\??\.json$", rr)         # json = <loopvar>.json
            if m:
                arr = r._local_array(m.group(1), len(code))
                if arr and (re.match(r"^\$input\b", arr) or (
                        re.match(r"^\w+$", arr) and re.match(
                            r"^\$input\b", r.assign.get(arr, "")))):
                    input_vars.add(v)
        seen: set = set()
        for m in re.finditer(
                r"(\w+|\$json)\s*(?:\?\.)?\.?\s*hasOwnProperty\s*\(\s*['\"](\w+)['\"]", code):
            var, key = m.group(1), m.group(2)
            if var not in input_vars:
                continue
            if key in inkeys or key in seen:
                continue
            seen.add(key)
            out.append({"sev": "haut", "cls": "dataflow", "node": name,
                        "msg": f"teste la clé '{key}' qu'AUCUN nœud amont ne produit "
                               "-> branche morte (jamais exécutée, récap/dédup vide)"})
    return out


_EMPTY_INIT = re.compile(r"^(0|0\.0|\[\s*\]|\{\s*\}|''|\"\"|``)$")
# appels PURS (ne mutent pas un argument par référence) -> passer une var dedans n'est
# pas une mutation. Tout autre appel avec la var en argument -> prudence (mutation possible).
_PURE_CALLS = {"JSON", "Math", "String", "Number", "Boolean", "Array", "console",
               "parseInt", "parseFloat", "isNaN", "stringify", "parse", "map", "filter",
               "keys", "values", "entries", "isArray", "from", "max", "min", "round",
               "floor", "ceil", "abs", "toISOString", "slice", "now", "length", "find",
               "includes", "join", "split", "toLowerCase", "toUpperCase", "trim"}


def _split_top(s: str, sep: str = ",") -> list:
    out = []
    depth = 0
    start = 0
    instr = None
    for i, c in enumerate(s):
        if instr:
            if c == instr and s[i - 1] != "\\":
                instr = None
            continue
        if c in "'\"`":
            instr = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == sep and depth == 0:
            out.append(s[start:i])
            start = i + 1
    out.append(s[start:])
    return out


def _empty_vars(code: str) -> dict:
    """Variables déclarées avec un init VIDE/ZÉRO (0, [], {}, '')."""
    out = {}
    for m in re.finditer(r"\b(?:const|let|var)\s+([^;]+?);", code):
        for part in _split_top(m.group(1)):
            mm = re.match(r"\s*(\w+)\s*=\s*(.+)$", part.strip(), re.S)
            if mm and _EMPTY_INIT.match(mm.group(2).strip()):
                out[mm.group(1)] = mm.group(2).strip()
    return out


def _mutated(code: str, v: str) -> bool:
    """La variable est-elle modifiée quelque part (réassignée, ++, +=, push/set/add, index,
    ou passée à un appel non pur qui pourrait la muter par référence) ?"""
    e = re.escape(v)
    if re.search(rf"\b{e}\s*(?:\+\+|--)", code) or re.search(rf"(?:\+\+|--)\s*{e}\b", code):
        return True
    if re.search(rf"\b{e}\s*(?:\+|-|\*|/|%|&|\||\^|\?\?|&&|\|\|)=(?!=)", code):
        return True
    if re.search(rf"\b{e}\.(?:push|pop|shift|unshift|splice|fill|sort|reverse|set|add|"
                 rf"delete|copyWithin|assign)\s*\(", code):
        return True
    if re.search(rf"\b{e}\s*\[[^\]]*\]\s*=(?!=)", code):
        return True
    if len(re.findall(rf"(?<![.\w]){e}\s*=(?!=)", code)) > 1:   # réassignation (>1 `v =`)
        return True
    for m in re.finditer(r"(\w+)\s*\(([^()]*)\)", code):        # passée à un appel non pur
        if m.group(1) in _PURE_CALLS:
            continue
        if re.search(rf"(?<![.\w]){e}(?![.\w])", m.group(2)):
            return True
    return False


def _output_vars(code: str) -> dict:
    """clé de sortie json -> variable primaire, quand la valeur est une VARIABLE (pas un
    littéral, pas un appel, pas une lecture de propriété)."""
    out = {}
    for block, _ in _json_blocks(code):
        for seg in _split_top(block):
            seg = seg.strip()
            if not seg or seg.startswith("..."):
                continue
            m = re.match(r"^([A-Za-z_$][\w$]*)\s*:\s*(.+)$", seg, re.S)
            if m:
                val = m.group(2).strip()
                head = re.split(r"\|\||\?\?", val)[0].strip()   # `v || 0` / `v ?? []`
                mv = re.match(r"^([A-Za-z_$][\w$]*)$", head)
                if mv and mv.group(1) not in ("true", "false", "null", "undefined"):
                    out[m.group(1)] = mv.group(1)
                continue
            msh = re.match(r"^([A-Za-z_$][\w$]*)$", seg)         # raccourci { var }
            if msh:
                out[msh.group(1)] = msh.group(1)
    return out


def dead_aggregates(wf: dict) -> list[dict]:
    """Défauts 'agrégat mort' : un nœud Code qui LIT tous ses items (.all()) sort une clé
    liée à une variable déclarée VIDE/0 et JAMAIS modifiée -> le champ est toujours vide,
    quel que soit l'entrée (récap/compteur figé). Bug SILENCIEUX (tout vert, sortie creuse).
    Vu en réel : agrégateur CRM 'réparé' en le vidant (chaudsN/listeChauds/tousContacts=0/[])."""
    out = []
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".code"):
            continue
        code = str((n.get("parameters") or {}).get("jsCode")
                   or (n.get("parameters") or {}).get("code") or "")
        if ".all()" not in code:                 # contexte d'agrégation : lit N items
            continue
        empt = _empty_vars(code)
        if not empt:
            continue
        dead = [k for k, var in _output_vars(code).items()
                if var in empt and not _mutated(code, var)]
        if dead:
            uniq = sorted(set(dead))
            out.append({"sev": "haut", "cls": "dataflow", "node": n.get("name"),
                        "msg": "sort la/les clé(s) " + ", ".join(uniq[:6]) + " figée(s) à "
                        "vide/0 (jamais calculée(s) alors que le nœud lit tous les items) "
                        "-> agrégat / récap toujours vide"})
    return out


_REF_NODE = re.compile(r"\$\(\s*['\"]([^'\"]+)['\"]\s*\)"
                       r"(?:\.(?:item|first\(\)|last\(\)|all\(\)\[\d+\]))?"
                       r"\.json(?:\[['\"]|\.)(\w+)")
_REF_SELF = re.compile(r"\$json(?:\[['\"]|\.)(\w+)")


def _canonical_field(name: str) -> str:
    """Normalize spelling-only field variants (``order_id`` / ``orderId``)."""
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def _unique_canonical_field(missing: str, produced) -> str | None:
    """Return the sole spelling-equivalent produced key, otherwise abstain."""
    matches = sorted({str(key) for key in (produced or ())
                      if str(key) != missing
                      and _canonical_field(str(key)) == _canonical_field(missing)})
    return matches[0] if len(matches) == 1 else None


def _all_strings(value):
    """Yield every string value from a nested n8n parameter object."""
    if isinstance(value, dict):
        for child in value.values():
            yield from _all_strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _all_strings(child)
    elif isinstance(value, str):
        yield value


def _without_comments(value: str) -> str:
    """Blank JavaScript comments while preserving character offsets for replacements."""
    def _blank(match):
        return "".join("\n" if char == "\n" else " " for char in match.group(0))
    value = re.sub(r"/\*[\s\S]*?\*/", _blank, value)
    return re.sub(r"(?<!:)//[^\n]*", _blank, value)


def canonical_field_defects(wf: dict) -> list[dict]:
    """Find provable spelling-only field mismatches.

    The detector only acts when the producer contract is complete and exactly one
    produced field has the same canonical spelling.  It deliberately abstains for
    opaque sources and ambiguous contracts, so the paired fixer never invents a field.
    ``_needle`` and ``_replacement`` are an internal deterministic repair contract.
    """
    outs = output_keys(wf)
    defects: list[dict] = []
    seen: set[tuple[str, str, str]] = set()

    def _input_keys(node_name: str):
        parents = _preds(wf, node_name)
        if not parents:
            return None
        keys: set[str] = set()
        for parent in parents:
            produced = outs.get(parent)
            if produced is None:
                return None
            keys.update(str(key) for key in produced)
        return frozenset(keys) if keys else None

    for node in wf.get("nodes") or []:
        node_name = str(node.get("name") or "?")
        input_keys = None
        for value in _all_strings(node.get("parameters") or {}):
            scanned = _without_comments(value)
            for match in _REF_NODE.finditer(scanned):
                source, missing = match.group(1), match.group(2)
                produced = outs.get(source)
                if not produced or missing in produced:
                    continue
                replacement_key = _unique_canonical_field(missing, produced)
                if not replacement_key:
                    continue
                needle = match.group(0)
                replacement = (value[match.start():match.start(2)] + replacement_key
                               + value[match.end(2):match.end()])
                signature = (node_name, needle, replacement)
                if signature in seen:
                    continue
                seen.add(signature)
                defects.append({
                    "sev": "haut", "cls": "dataflow",
                    "subclass": "canonical_field", "node": node_name,
                    "msg": f"lit le champ '{missing}' absent alors que « {source} » "
                           f"produit l'unique variante '{replacement_key}' -> valeur "
                           "undefined/vide au runtime",
                    "_needle": needle, "_replacement": replacement,
                })
            if "$json" not in value:
                continue
            if input_keys is None:
                input_keys = _input_keys(node_name)
            if not input_keys:
                continue
            for match in _REF_SELF.finditer(scanned):
                missing = match.group(1)
                if missing in input_keys:
                    continue
                replacement_key = _unique_canonical_field(missing, input_keys)
                if not replacement_key:
                    continue
                needle = match.group(0)
                replacement = (value[match.start():match.start(1)] + replacement_key
                               + value[match.end(1):match.end()])
                signature = (node_name, needle, replacement)
                if signature in seen:
                    continue
                seen.add(signature)
                defects.append({
                    "sev": "haut", "cls": "dataflow",
                    "subclass": "canonical_field", "node": node_name,
                    "msg": f"lit le champ '{missing}' absent alors que l'entrée produit "
                           f"l'unique variante '{replacement_key}' -> valeur "
                           "undefined/vide au runtime",
                    "_needle": needle, "_replacement": replacement,
                })
    return defects


def unmerged_input_defects(wf: dict) -> list[dict]:
    """Find Code aggregators wired directly to several independent main inputs.

    In n8n, direct incoming branches can trigger the Code node separately; therefore
    ``$input.all()`` does not prove that all branches are present in one execution.  A
    Merge in append mode is the explicit synchronization contract.  We only flag Code
    nodes that state the all-items intent and have 2..10 distinct direct parents.
    """
    nodes_by_name = {str(node.get("name") or ""): node
                     for node in wf.get("nodes") or []}
    connections = wf.get("connections") or {}

    def _successors(name: str) -> set[str]:
        return {str(link.get("node"))
                for output in (connections.get(name, {}).get("main") or [])
                for link in (output or []) if isinstance(link, dict) and link.get("node")}

    def _reaches(source: str, target: str) -> bool:
        seen: set[str] = set()
        stack = list(_successors(source))
        while stack:
            current = stack.pop()
            if current == target:
                return True
            if current in seen:
                continue
            seen.add(current)
            stack.extend(_successors(current))
        return False

    def _branch_descendants(source: str, output_index: int) -> set[str]:
        outputs = connections.get(source, {}).get("main") or []
        initial = outputs[output_index] if output_index < len(outputs) else []
        seen = {str(link.get("node")) for link in (initial or [])
                if isinstance(link, dict) and link.get("node")}
        stack = list(seen)
        while stack:
            current = stack.pop()
            for child in _successors(current):
                if child not in seen:
                    seen.add(child)
                    stack.append(child)
        return seen

    def _are_exclusive_branch_outputs(parents: list[str]) -> bool:
        for source, source_node in nodes_by_name.items():
            source_type = (source_node.get("type") or "").lower()
            if not source_type.endswith((".if", ".switch")):
                continue
            outputs = connections.get(source, {}).get("main") or []
            memberships = []
            for parent in parents:
                indexes = {index for index in range(len(outputs))
                           if parent in _branch_descendants(source, index)}
                if not indexes:
                    break
                memberships.append(indexes)
            if len(memberships) == len(parents) and all(
                    left.isdisjoint(right)
                    for index, left in enumerate(memberships)
                    for right in memberships[index + 1:]):
                return True
        return False

    defects: list[dict] = []
    for node in wf.get("nodes") or []:
        if not (node.get("type") or "").lower().endswith(".code"):
            continue
        code = str((node.get("parameters") or {}).get("jsCode")
                   or (node.get("parameters") or {}).get("code") or "")
        if "$input.all()" not in code:
            continue
        parents = list(dict.fromkeys(_preds(wf, str(node.get("name") or ""))))
        if not 2 <= len(parents) <= 10:
            continue
        # Trigger alternatives, an existing merge, pagination chains and exclusive
        # IF/Switch branches are legitimate patterns observed in certified workflows.
        parent_types = [(nodes_by_name.get(parent, {}).get("type") or "").lower()
                        for parent in parents]
        if any(kind.endswith("trigger") or kind.endswith((".cron", ".merge"))
               for kind in parent_types):
            continue
        if any(_reaches(left, right) or _reaches(right, left)
               for index, left in enumerate(parents)
               for right in parents[index + 1:]):
            continue
        if _are_exclusive_branch_outputs(parents):
            continue
        # Merely using all() as a convenient passthrough is not proof of aggregation.
        # Require observable payload consumption/counting across the items.
        if not re.search(r"\b\w*items?\.length\b|\.reduce\s*\(", code):
            continue
        defects.append({
            "sev": "haut", "cls": "dataflow",
            "subclass": "unmerged_inputs", "node": node.get("name"),
            "parents": parents,
            "msg": f"agrège $input.all() mais reçoit {len(parents)} branches directement "
                   "sans Merge append -> chaque branche peut être traitée séparément",
        })
    return defects


# Paramètres CRITIQUES : une expression qui s'y résout à '' fait PLANTER le nœud (pas juste
# une colonne vide). Ce sont exactement les échecs vus dans les leçons (sheet '', email
# invalide, canal introuvable, id de doc vide). On scope le verrou à eux -> précision.
_CRITICAL_PARAMS = {
    "documentid", "spreadsheetid", "sheetname", "fileid", "folderid", "driveid",
    "sendto", "to", "toemail", "recipient", "channel", "channelid", "chatid",
    "calendarid", "baseid", "tableid", "phonenumber", "phone", "conversationid",
}


def _critical_strings(obj, crit=False):
    """Chaînes situées sous un paramètre CRITIQUE (contexte hérité dans les sous-objets,
    ex: documentId -> {value: '={{...}}'})."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _critical_strings(v, crit or str(k).lower() in _CRITICAL_PARAMS)
    elif isinstance(obj, list):
        for v in obj:
            yield from _critical_strings(v, crit)
    elif isinstance(obj, str) and crit:
        yield obj


def dead_param_refs(wf: dict) -> list[dict]:
    """Défauts 'paramètre CRITIQUE vide au runtime' : un paramètre fatal (sheetName,
    documentId, destinataire email, canal...) lit $json.KEY ou $('Nœud').json.KEY dont la
    clé KEY n'est JAMAIS produite en amont (entrée prouvée complète) -> se résout à '' à
    l'exécution et fait PLANTER le nœud ('Can not get sheet with a value of', 'Invalid
    email', 'channel_not_found'). Même moteur que dead_reads ; s'abstient si l'amont est
    inconnu (opaque). Scopé aux paramètres critiques pour rester à ~0 faux positif."""
    outs = output_keys(wf)
    nodes = wf.get("nodes") or []

    def _pred_union(name):
        ps = _preds(wf, name)
        if not ps:
            return None
        acc = set()
        for p in ps:
            k = outs.get(p)
            if k is None:
                return None
            acc |= k
        return acc

    out = []
    for n in nodes:
        t = (n.get("type") or "").lower()
        if t.endswith(".code"):          # les nœuds Code sont couverts par dead_reads
            continue
        seen = set()
        pu = None
        pu_done = False
        for val in _critical_strings(n.get("parameters") or {}):
            if "$(" not in val and "$json" not in val:
                continue
            for m in _REF_NODE.finditer(val):
                src, key = m.group(1), m.group(2)
                ok = outs.get(src)
                # sortie connue ET NON VIDE : un ensemble vide est presque toujours un
                # artefact de passthrough sous-résolu (ex: items.push({ json })), pas un
                # vrai « ne produit rien » -> on s'abstient pour rester à ~0 faux positif.
                if ok and key not in ok and (src, key) not in seen:
                    seen.add((src, key))
                    out.append({"sev": "haut", "cls": "dataflow", "node": n.get("name"),
                                "msg": f"paramètre critique : lit $('{src}').json.{key} — clé "
                                       f"jamais produite par « {src} » -> VIDE au runtime, "
                                       "le nœud plante"})
            if "$json" in val:
                if not pu_done:
                    pu, pu_done = _pred_union(n.get("name")), True
                if pu:                       # connu ET non vide (cf. garde ci-dessus)
                    for m in _REF_SELF.finditer(val):
                        key = m.group(1)
                        if key not in pu and ("$json", key) not in seen:
                            seen.add(("$json", key))
                            out.append({"sev": "haut", "cls": "dataflow",
                                        "node": n.get("name"),
                                        "msg": f"paramètre critique : lit $json.{key} — clé "
                                               "jamais produite par l'étape précédente -> "
                                               "VIDE au runtime, le nœud plante"})
    return out


if __name__ == "__main__":
    import glob
    import json
    import pathlib
    import sys
    if len(sys.argv) > 1:
        wf = json.load(open(sys.argv[1]))
        for d in dead_reads(wf):
            print(f"[{d['sev']}] {d['node']} :: {d['msg']}")
        print("--- sorties par nœud ---")
        for nm, k in output_keys(wf).items():
            print(f"  {nm}: {'INCONNU' if k is None else sorted(k)}")
    else:
        HERE = pathlib.Path(__file__).parent
        for f in glob.glob(str(HERE / "outputs" / "**" / "*.json"), recursive=True):
            try:
                d = json.load(open(f))
            except Exception:  # noqa: BLE001
                continue
            wf = d.get("workflow") if isinstance(d, dict) and "nodes" not in d else d
            if isinstance(wf, dict) and "nodes" in wf:
                for x in dead_reads(wf):
                    print(f"{pathlib.Path(f).name}: {x['node']} :: {x['msg'][:70]}")


_IA_PROMPT_KEYS = ("content", "text", "message", "prompt", "prompt_analyse", "query")


def dead_prompt_refs(wf: dict) -> list[dict]:
    """Prompt d'un nœud IA (gemini/agent/lmchat/openai) qui lit $json.KEY ou
    $('Nœud').json.KEY dont la clé KEY n'est JAMAIS produite en amont (entrée prouvée
    complète) -> l'IA analyse « undefined », livrable creux mais tout-vert (vu build
    GLM : prompt lit $json.contact inexistant). Même moteur que dead_param_refs ;
    s'abstient si l'amont est opaque -> ~0 faux positif. Scopé aux champs de prompt IA."""
    outs = output_keys(wf)
    nodes = wf.get("nodes") or []

    def _pu(name):
        ps = _preds(wf, name)
        if not ps:
            return None
        acc = set()
        for p in ps:
            k = outs.get(p)
            if k is None:
                return None
            acc |= k
        return acc

    def _strings(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if str(k).lower() in _IA_PROMPT_KEYS and isinstance(v, str):
                    yield v
                else:
                    yield from _strings(v)
        elif isinstance(o, list):
            for v in o:
                yield from _strings(v)

    # union de TOUTES les clés connues du graphe (abstention si un nœud est opaque)
    known = set()
    for k in outs.values():
        if k is not None:
            known |= k
    out = []
    for n in nodes:
        t = (n.get("type") or "").lower()
        # nœuds LLM SIMPLES uniquement (gemini/openai text) : les .agent ont un câblage
        # multi-entrées langchain (ai_languageModel/ai_tool) que le moteur linéaire ne
        # modélise pas -> on s'abstient pour rester à 0 faux positif (vu squelette agent).
        if t.endswith(".agent") or not any(x in t for x in ("gemini", "openai")):
            continue
        pu = _pu(n.get("name"))
        seen = set()
        for val in _strings(n.get("parameters") or {}):
            if "$(" not in val and "$json" not in val:
                continue
            for m in _REF_NODE.finditer(val):
                src, key = m.group(1), m.group(2)
                ok = outs.get(src)
                if ok is not None and key not in ok and (src, key) not in seen:
                    seen.add((src, key))
                    out.append({"sev": "haut", "cls": "substance",
                                "node": n.get("name", "?"),
                                "msg": f"le prompt IA lit $('{src}').{key} qu'aucun nœud "
                                       "amont ne produit -> l'IA analysera « undefined »"})
            # self-ref : ne flaguer QUE si la clé n'est produite NULLE PART dans le
            # graphe ET que l'amont direct est connu (pas opaque)
            if pu is not None:
                for m in _REF_SELF.finditer(val):
                    key = m.group(1)
                    if key not in known and ("$json", key) not in seen:
                        seen.add(("$json", key))
                        out.append({"sev": "haut", "cls": "substance",
                                    "node": n.get("name", "?"),
                                    "msg": f"le prompt IA lit $json.{key} produit par "
                                           "aucun nœud -> l'IA analysera « undefined »"})
    return out


# ── cascade de compte transitive (partagée avec le sandbox _ce_execute) ───────────
_FLOW_SUFFIXES = (".set", ".merge", ".if", ".filter", ".noop", ".splitinbatches",
                  ".wait", ".stickynote", ".code")


def _auth_ancestor(start: str, parents: dict, by: dict, pstat: dict) -> str | None:
    """Remonte TOUTE l'ascendance de `start` (au-delà des nœuds de flux merge/if/code…)
    et renvoie le 1er ancêtre bloqué par un COMPTE non connecté : statut 'auth', ou 'skip'
    sur un nœud de SERVICE (HubSpot, Shopify, Stripe… — jamais un simple nœud de flux).

    Sert à déclasser une sortie vide / agrégation vide qui, au banc, découle en réalité
    d'une source sans données (compte à connecter) — « vérifiable après connexion », pas un
    défaut. Le sandbox ne déclassait que sur le PARENT DIRECT ; un agrégateur derrière un
    Merge (nœud de flux) ratait la cascade et comptait rouge à tort (classe agrégation-vide,
    ag011/ag028). Pur et testable : `parents` nom->[parents directs], `by` nom->nœud,
    `pstat` nom->statut déjà calculé. None si aucune source à compte en amont."""
    seen: set = set()
    stack = list(parents.get(start, []))
    while stack:
        a = stack.pop()
        if a in seen:
            continue
        seen.add(a)
        st = pstat.get(a)
        if st == "auth" or (st == "skip" and not any(
                (by.get(a, {}).get("type") or "").lower().endswith(x)
                for x in _FLOW_SUFFIXES)):
            return a
        stack.extend(parents.get(a, []))
    return None
