#!/usr/bin/env python3
"""Static validator + auto-repair — the free, instant first stage of the pipeline.

Catches (and where possible REPAIRS) the fault classes measured in the n=25 eval,
before any import/execution:

  V1 dangling connections   (4/25!)  -> AUTO-REPAIR: drop the dead branch
  V2 unknown node types     (1/25)   -> AUTO-REPAIR: fuzzy-map to the closest real
                                        type when unambiguous, else flag
  V3 code-node JS syntax             -> node --check (exact line reported)
  V4 expression references $('Name') -> must point to an existing node
  V5 duplicate node names            -> connections are name-keyed; dups corrupt
  V6 no trigger/start node           -> flag (workflow can never run)

Usage:
    python3 validator.py <workflow.json>          # validate + report
    python3 validator.py <workflow.json> --fix    # validate + write repaired file
As a library: `report = validate(wf, catalog); wf2 = repair(wf, report)`.
"""

from __future__ import annotations

import difflib
import json
import pathlib
import re
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).parent


def _catalog() -> set[str]:
    return set(json.load(open(HERE / "nodes_catalog.json")))


_SCHEMAS: dict | None = None


def _schemas() -> dict:
    global _SCHEMAS
    if _SCHEMAS is None:
        try:
            _SCHEMAS = json.load(open(HERE / "schemas.json"))
        except Exception:  # noqa: BLE001
            _SCHEMAS = {}
    return _SCHEMAS


def _rl_params(node_type: str) -> set[str]:
    """Names of resourceLocator params for this node type (from real schemas)."""
    s = _schemas().get(node_type) or {}
    return {p["name"] for p in s.get("properties", [])
            if p.get("type") == "resourceLocator"}


def validate(wf: dict, catalog: set[str] | None = None) -> list[dict]:
    """Return a list of issues: {code, severity, node, detail, fixable}."""
    catalog = catalog or _catalog()
    cat_lower = {c.lower(): c for c in catalog}
    issues: list[dict] = []
    nodes = wf.get("nodes") or []
    names = [n.get("name", "") for n in nodes]
    name_set = set(names)

    # V5 duplicate names
    for nm in {x for x in names if names.count(x) > 1}:
        issues.append({"code": "V5-dup-name", "severity": "error", "node": nm,
                       "detail": "duplicate node name (connections are name-keyed)",
                       "fixable": False})

    # V2 unknown node types (+ fuzzy suggestion)
    for n in nodes:
        t = str(n.get("type", ""))
        if t.lower() not in cat_lower:
            sugg = difflib.get_close_matches(t, list(catalog), n=1, cutoff=0.8)
            issues.append({"code": "V2-unknown-node", "severity": "error",
                           "node": n.get("name"), "detail": f"type '{t}' n'existe pas",
                           "suggestion": sugg[0] if sugg else None,
                           "fixable": bool(sugg)})

    # V1 dangling connection targets + sources
    conns = wf.get("connections") or {}
    for src, outs in conns.items():
        if src not in name_set:
            issues.append({"code": "V1-dangling-src", "severity": "error", "node": src,
                           "detail": "connection FROM a node that doesn't exist",
                           "fixable": True})
            continue
        for ctype, branches in (outs or {}).items():
            for bi, branch in enumerate(branches or []):
                for tgt in (branch or []):
                    # weak models sometimes emit plain-string targets
                    tname = tgt.get("node") if isinstance(tgt, dict) else tgt
                    if tgt and tname not in name_set:
                        issues.append({
                            "code": "V1-dangling-target", "severity": "error",
                            "node": src,
                            "detail": f"-> '{tname}' ({ctype}[{bi}]) n'existe pas",
                            "fixable": True})

    # V3 JS syntax of Code nodes
    for n in nodes:
        if str(n.get("type", "")).endswith(".code"):
            js = (n.get("parameters") or {}).get("jsCode") or ""
            if not js.strip():
                continue
            wrapped = "async function __eval(){\n" + js + "\n}"
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
                f.write(wrapped)
                tmp = f.name
            r = subprocess.run(["node", "--check", tmp], capture_output=True, text=True)
            pathlib.Path(tmp).unlink(missing_ok=True)
            if r.returncode != 0:
                msg = (r.stderr or "").strip().splitlines()
                issues.append({"code": "V3-js-syntax", "severity": "error",
                               "node": n.get("name"),
                               "detail": (msg[-1] if msg else "syntax error")[:160],
                               "fixable": False})

    # V4 expression references to nonexistent nodes
    # ensure_ascii=False : sans lui, « Créer » devient Cr\u00e9er dans le blob et
    # CHAQUE référence $('nom accentué') est flaguée fantôme à tort (rapport Léo
    # 19/07 : « quasi chaque build » — les noms français ont presque tous un accent).
    blob_per_node = {n.get("name"): json.dumps(n.get("parameters", {}),
                                               ensure_ascii=False)
                     for n in nodes}
    for nm, blob in blob_per_node.items():
        for ref in set(re.findall(r"\$\(\s*['\"]([^'\"]+)['\"]\s*\)", blob)):
            if ref not in name_set:
                issues.append({"code": "V4-bad-expr-ref", "severity": "error",
                               "node": nm,
                               "detail": f"expression référence $('{ref}') qui n'existe pas",
                               "fixable": False})

    # V7 self-connections (node wired to itself — always invalid)
    for src, outs in conns.items():
        for ctype, branches in (outs or {}).items():
            for branch in (branches or []):
                for t in (branch or []):
                    tname = t.get("node") if isinstance(t, dict) else t
                    if tname == src:
                        issues.append({"code": "V7-self-connection",
                                       "severity": "error", "node": src,
                                       "detail": f"connecté à lui-même ({ctype})",
                                       "fixable": True})

    # V8 agent without a model sub-node (top weak-model fault: model put in the
    # agent's params instead of a separate lmChat* node wired via ai_languageModel)
    agents = [n for n in nodes if str(n.get("type", "")).endswith(".agent")]
    for a in agents:
        has_model = False
        for src, outs in conns.items():
            if src == a.get("name"):
                continue
            for t in ((outs or {}).get("ai_languageModel") or [[]])[0] or []:
                tname = t.get("node") if isinstance(t, dict) else t
                if tname == a.get("name"):
                    has_model = True
        if not has_model:
            issues.append({"code": "V8-agent-no-model", "severity": "error",
                           "node": a.get("name"),
                           "detail": "agent sans node modèle câblé en ai_languageModel",
                           "fixable": True})

    # V9 resourceLocator params given as plain strings ("Could not get parameter")
    for n in nodes:
        rls = _rl_params(str(n.get("type", "")))
        for pname in rls:
            v = (n.get("parameters") or {}).get(pname)
            if isinstance(v, (str, int)) and v != "":
                issues.append({"code": "V9-resourcelocator-string",
                               "severity": "error", "node": n.get("name"),
                               "detail": f"param '{pname}' doit être un "
                                         f"resourceLocator, pas une string",
                               "fixable": True})

    # V12 network calls inside Code nodes (no network in the JS runner!)
    net_pat = re.compile(r"\bfetch\s*\(|https?\.request|axios|XMLHttpRequest|"
                         r"this\.helpers\.httpRequest|\$http", re.I)
    for n in nodes:
        if str(n.get("type", "")).endswith(".code"):
            js = (n.get("parameters") or {}).get("jsCode") or ""
            if net_pat.search(js):
                issues.append({"code": "V12-network-in-code", "severity": "error",
                               "node": n.get("name"),
                               "detail": "appel réseau dans un Code node (interdit "
                                         "en n8n) — utiliser un node HTTP Request",
                               "fixable": False})

    # V13 executeCommand unavailable at runtime (n8n 2.x defaults)
    for n in nodes:
        if str(n.get("type", "")).endswith(".executeCommand"):
            issues.append({"code": "V13-executecommand", "severity": "error",
                           "node": n.get("name"),
                           "detail": "executeCommand indisponible au runtime "
                                     "(n8n 2.x) — à remplacer",
                           "fixable": True})

    # V6 no trigger
    def is_start(t: str) -> bool:
        t = t.lower()
        if "respondtowebhook" in t:
            return False
        return "trigger" in t or t.endswith(".webhook") or "emailreadimap" in t
    if nodes and not any(is_start(str(n.get("type", ""))) for n in nodes):
        issues.append({"code": "V6-no-trigger", "severity": "warn", "node": None,
                       "detail": "aucun node de départ (trigger/webhook)",
                       "fixable": False})
    return issues


def repair(wf: dict, issues: list[dict]) -> tuple[dict, list[str]]:
    """Apply safe auto-repairs. Returns (workflow, list of repairs applied)."""
    applied: list[str] = []
    name_set = {n.get("name") for n in (wf.get("nodes") or [])}
    conns = wf.get("connections") or {}

    # drop dangling sources
    for src in [s for s in list(conns) if s not in name_set]:
        del conns[src]
        applied.append(f"removed connections from ghost node '{src}'")

    # drop dangling targets; normalize string targets to dicts on the way
    for src, outs in conns.items():
        for ctype, branches in (outs or {}).items():
            for bi, branch in enumerate(branches or []):
                norm = []
                for t in (branch or []):
                    if isinstance(t, str):
                        t = {"node": t, "type": ctype, "index": 0}
                    norm.append(t)
                keep = [t for t in norm if isinstance(t, dict) and t.get("node") in name_set]
                if len(keep) != len(norm):
                    dead = [t.get("node") for t in norm
                            if isinstance(t, dict) and t.get("node") not in name_set]
                    applied.append(f"dropped dangling target(s) {dead} from '{src}'")
                branches[bi] = keep

    # fuzzy-fix unambiguous unknown node types
    for i in issues:
        if i["code"] == "V2-unknown-node" and i.get("suggestion"):
            for n in wf.get("nodes") or []:
                if n.get("name") == i["node"]:
                    applied.append(f"node type '{n['type']}' -> '{i['suggestion']}'")
                    n["type"] = i["suggestion"]

    # V7: drop self-connections
    for src, outs in conns.items():
        for ctype, branches in (outs or {}).items():
            for bi, branch in enumerate(branches or []):
                keep = [t for t in (branch or [])
                        if (t.get("node") if isinstance(t, dict) else t) != src]
                if len(keep) != len(branch or []):
                    applied.append(f"dropped self-connection on '{src}' ({ctype})")
                branches[bi] = keep

    # V10: top-level 'collection' params required by node code but absent
    # (e.g. IF v2 crashes "Could not get parameter" without options:{})
    for n in wf.get("nodes") or []:
        s = _schemas().get(str(n.get("type", ""))) or {}
        params = n.setdefault("parameters", {})
        for p in s.get("properties", []):
            if p.get("type") == "collection" and p["name"] not in params:
                params[p["name"]] = {}
                applied.append(f"'{n.get('name')}': +{p['name']}:{{}} (collection requise)")

    # V11: missing node positions (import-rejected 'position Required')
    for i, n in enumerate(wf.get("nodes") or []):
        if not isinstance(n.get("position"), list) or len(n.get("position", [])) != 2:
            n["position"] = [i * 220, 0]
            applied.append(f"'{n.get('name')}': +position auto")

    # V9: wrap plain-string resourceLocator params — ONLY if the node instance
    # is on the latest typeVersion (older versions often want plain strings;
    # measured: lmChatOpenAi v1 wants a STRING model, v1.3 a resourceLocator)
    for n in wf.get("nodes") or []:
        node_type = str(n.get("type", ""))
        rls = _rl_params(node_type)
        if not rls:
            continue
        latest = (_schemas().get(node_type) or {}).get("typeVersion")
        nv = n.get("typeVersion")
        older = (latest is not None and nv is not None
                 and float(nv) < float(latest))
        params = n.get("parameters") or {}
        for pname in rls:
            v = params.get(pname)
            if older:
                # BIDIRECTIONNEL: une vieille version veut une STRING — déballer
                # un resourceLocator posé à tort ("model.includes is not a function")
                if isinstance(v, dict) and "value" in v:
                    params[pname] = v["value"]
                    applied.append(f"'{n.get('name')}'.{pname}: resourceLocator -> "
                                   f"string (node v{nv} < v{latest})")
                continue
            if isinstance(v, (str, int)) and v != "":
                params[pname] = {"__rl": True, "mode": "list", "value": v,
                                 "cachedResultName": str(v)}
                applied.append(f"'{n.get('name')}'.{pname}: string -> resourceLocator")

    # V9-inverse GÉNÉRAL: un objet {value:...} posé sur un param que le schéma
    # ne déclare PAS resourceLocator -> déballer ("model.includes is not a function")
    for n in wf.get("nodes") or []:
        s = _schemas().get(str(n.get("type", ""))) or {}
        rl_names = {p["name"] for p in s.get("properties", [])
                    if p.get("type") == "resourceLocator"}
        declared = {p["name"] for p in s.get("properties", [])}
        for pname, v in list((n.get("parameters") or {}).items()):
            if (isinstance(v, dict) and "value" in v and ("__rl" in v or "mode" in v)
                    and pname in declared and pname not in rl_names):
                n["parameters"][pname] = v["value"]
                applied.append(f"'{n.get('name')}'.{pname}: objet-RL -> valeur "
                               f"(schéma non-RL)")

    # V13: replace executeCommand with NoOp (unavailable at runtime)
    for n in wf.get("nodes") or []:
        if str(n.get("type", "")).endswith(".executeCommand"):
            applied.append(f"executeCommand -> NoOp: '{n.get('name')}'")
            n["type"] = "n8n-nodes-base.noOp"
            n["parameters"] = {}

    # V8: synthesize a model sub-node for agents that lack one
    for i in issues:
        if i["code"] != "V8-agent-no-model":
            continue
        agent_name = i["node"]
        model_name = f"Chat Model ({agent_name})"[:60]
        if model_name in name_set:
            continue
        wf["nodes"].append({
            "parameters": {"model": {"__rl": True, "mode": "list",
                                     "value": "gpt-4o-mini",
                                     "cachedResultName": "gpt-4o-mini"},
                           "options": {}},
            "name": model_name,
            "type": "@n8n/n8n-nodes-langchain.lmChatOpenAi",
            "typeVersion": 1.2, "position": [-1800, 400],
        })
        name_set.add(model_name)
        conns.setdefault(model_name, {})["ai_languageModel"] = [[
            {"node": agent_name, "type": "ai_languageModel", "index": 0}]]
        applied.append(f"synthesized model sub-node for agent '{agent_name}'")
    return wf, applied


def main() -> None:
    path = sys.argv[1]
    fix = "--fix" in sys.argv
    wf = json.load(open(path))
    issues = validate(wf)
    errs = [i for i in issues if i["severity"] == "error"]
    print(f"{path}: {len(errs)} erreurs, {len(issues)-len(errs)} warnings")
    for i in issues:
        print(f"  [{i['code']}] {i.get('node')}: {i['detail']}"
              + (f"  (suggestion: {i['suggestion']})" if i.get("suggestion") else ""))
    if fix and issues:
        wf2, applied = repair(wf, issues)
        out = path.replace(".json", ".fixed.json")
        json.dump(wf2, open(out, "w"), indent=1)
        print(f"réparations: {applied}\n-> {out}")


if __name__ == "__main__":
    main()
