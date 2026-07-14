#!/usr/bin/env python3
"""Rich error telemetry — the fuel of the fix-loop.

A one-line error message caps every repairer (measured: Sonnet 3/9, Flash 3/18).
This module builds the full autopsy of a failed sandbox execution:

  * unflatten()        — proper parser for n8n's `flatted` execution format
                         (arrays where every nested string value is a pointer).
  * execution_report() — per-node: ran or not, items out, trimmed output sample,
                         the FAILING node's input + parameters, error w/ stack line.
  * config_issues()    — our own pre-flight "workflow has issues" detector:
                         required params (from schemas.json) left empty, and
                         credential references that don't exist in the sandbox.
"""

from __future__ import annotations

import json
import pathlib
import sqlite3

HERE = pathlib.Path(__file__).parent
DB = HERE.parent / "sandbox" / ".n8n" / "database.sqlite"

EVAL_CRED_IDS = {"EVALCREDOPENAI1", "EVALCREDOLLAMA1", "EVALCREDGEMINI1",
                 "EVALCREDANTHRO1", "EVALCREDGROQ001", "EVALCREDMISTRAL",
                 "EVALCREDOROUTER", "EVALCREDDEEPSK1", "EVALCREDXAI0001",
                 "EVALCREDCOHERE1", "EVALCREDHF00001", "EVALCREDQDRANT1"}


# --------------------------------------------------------------------------- #
# flatted parser (https://github.com/WebReflection/flatted): root at index 0;
# inside containers, EVERY string value is a stringified index into the array.
# --------------------------------------------------------------------------- #
def unflatten(arr):
    if not isinstance(arr, list) or not arr:
        return arr
    memo: dict[int, object] = {}

    def resolve(i: int):
        if i in memo:
            return memo[i]
        v = arr[i]
        if isinstance(v, dict):
            out: dict = {}
            memo[i] = out
            for k, x in v.items():
                out[k] = deref(x)
            return out
        if isinstance(v, list):
            out_l: list = []
            memo[i] = out_l
            for x in v:
                out_l.append(deref(x))
            return out_l
        memo[i] = v
        return v

    def deref(x):
        if isinstance(x, str) and x.isdigit() and int(x) < len(arr):
            return resolve(int(x))
        return x

    return resolve(0)


def _trim(obj, max_str=220, max_items=3, depth=0):
    """Shrink arbitrary data to a prompt-friendly sample."""
    if depth > 4:
        return "..."
    if isinstance(obj, str):
        return obj[:max_str] + ("…" if len(obj) > max_str else "")
    if isinstance(obj, dict):
        return {k: _trim(v, max_str, max_items, depth + 1)
                for k, v in list(obj.items())[:12]}
    if isinstance(obj, list):
        out = [_trim(v, max_str, max_items, depth + 1) for v in obj[:max_items]]
        if len(obj) > max_items:
            out.append(f"(+{len(obj)-max_items} items)")
        return out
    return obj


# --------------------------------------------------------------------------- #
def execution_report(workflow_id: str, db_path=DB) -> dict:
    """Full autopsy of the LATEST execution of `workflow_id`."""
    con = sqlite3.connect(db_path)
    row = con.execute(
        "SELECT e.id, e.status FROM execution_entity e "
        "WHERE e.workflowId=? ORDER BY e.id DESC LIMIT 1", (workflow_id,)).fetchone()
    if not row:
        return {"status": "no-execution"}
    eid, status = row
    data_row = con.execute(
        "SELECT data FROM execution_data WHERE executionId=?", (eid,)).fetchone()
    rep: dict = {"status": status, "nodes": {}, "error": None}
    if not (data_row and data_row[0]):
        return rep
    try:
        root = unflatten(json.loads(data_row[0]))
    except Exception as e:  # noqa: BLE001
        rep["parse_error"] = str(e)[:120]
        return rep

    result = (root or {}).get("resultData") or {}
    # global error
    err = result.get("error")
    if isinstance(err, dict):
        node = err.get("node")
        rep["error"] = {
            "message": str(err.get("message"))[:300],
            "description": str(err.get("description"))[:200] if err.get("description") else None,
            "node": (node.get("name") if isinstance(node, dict) else str(node))[:60]
                    if node else None,
            "stack_head": str(err.get("stack"))[:200] if err.get("stack") else None,
        }
    rep["last_node_executed"] = result.get("lastNodeExecuted")

    run_data = result.get("runData") or {}
    for name, runs in list(run_data.items())[:15]:
        if not isinstance(runs, list) or not runs:
            continue
        r0 = runs[-1]
        entry: dict = {"status": "ok"}
        if isinstance(r0, dict):
            if r0.get("error"):
                e0 = r0["error"]
                entry["status"] = "FAILED"
                entry["error"] = str((e0 or {}).get("message"))[:250] \
                    if isinstance(e0, dict) else str(e0)[:250]
            data = ((r0.get("data") or {}).get("main") or [[]])
            items = data[0] if data and isinstance(data[0], list) else []
            entry["items_out"] = len(items)
            if items and isinstance(items[0], dict):
                entry["output_sample"] = _trim(items[0].get("json"))
            src = r0.get("inputOverride") or None
        rep["nodes"][str(name)[:60]] = entry
    return rep


# --------------------------------------------------------------------------- #
def config_issues(wf: dict, schemas_path=HERE / "schemas.json") -> list[str]:
    """Pre-flight: required params left empty + phantom credential references."""
    try:
        schemas = json.load(open(schemas_path))
    except Exception:  # noqa: BLE001
        schemas = {}
    def _applicable(p: dict, params: dict) -> bool:
        """Le champ s'applique-t-il vraiment (displayOptions.show) à la config
        actuelle du node ? Évite de signaler des champs d'autres opérations."""
        for key, vals in (p.get("showWhen") or {}).items():
            if key.startswith("@"):
                continue
            cur = params.get(key)
            if isinstance(cur, dict):
                cur = cur.get("value")
            allowed = vals if isinstance(vals, list) else [vals]
            if cur not in allowed:
                return False
        return True

    issues: list[str] = []
    for n in wf.get("nodes") or []:
        t, name = n.get("type", ""), n.get("name", "?")
        params = n.get("parameters") or {}
        s = schemas.get(t)
        if s:
            for p in s.get("properties", []):
                if not p.get("required") or not _applicable(p, params):
                    continue
                pname = p["name"]
                v = params.get(pname)
                if v in (None, ""):
                    issues.append(f"{name}: param requis '{pname}' vide/absent")
                elif isinstance(v, dict) and "value" in v and v.get("value") in ("", None):
                    issues.append(f"{name}: param requis '{pname}'.value vide "
                                  f"(resourceLocator)")
        for ctype, cred in (n.get("credentials") or {}).items():
            cid = (cred or {}).get("id")
            if cid and cid not in EVAL_CRED_IDS:
                issues.append(f"CRED:{name}: credentials '{ctype}' référence l'id "
                              f"'{cid}' qui n'existe pas")
        # node whose schema REQUIRES credentials but none are set at all
        # (n8n marks the node "has issues" and refuses to execute)
        if s and s.get("credentials") and not n.get("credentials") \
                and not str(n.get("type", "")).endswith((".noOp", ".code")):
            issues.append(f"CRED:{name}: requiert des credentials "
                          f"({','.join(s['credentials'][:3])}) — aucune configurée")
    return issues[:20]


def build_context(pid: str, workflow_id: str, wf: dict) -> str:
    """The rich repair context string, prompt-ready."""
    rep = execution_report(workflow_id)
    iss = config_issues(wf)
    parts = []
    if rep.get("error"):
        e = rep["error"]
        parts.append(f"ERREUR: {e['message']}"
                     + (f"\nNODE FAUTIF: {e['node']}" if e.get("node") else "")
                     + (f"\nDESCRIPTION: {e['description']}" if e.get("description") else ""))
    if rep.get("last_node_executed"):
        parts.append(f"DERNIER NODE EXÉCUTÉ: {rep['last_node_executed']}")
    if rep.get("nodes"):
        lines = []
        for name, ent in rep["nodes"].items():
            l = f"  - {name}: {ent['status']}, {ent.get('items_out', '?')} items"
            if ent.get("error"):
                l += f" | erreur: {ent['error'][:120]}"
            if ent.get("output_sample") is not None:
                l += f" | sortie: {json.dumps(ent['output_sample'], ensure_ascii=False)[:260]}"
            lines.append(l)
        parts.append("EXÉCUTION PAR NODE:\n" + "\n".join(lines[:12]))
    if iss:
        parts.append("PROBLÈMES DE CONFIG DÉTECTÉS (pré-vol):\n  - " + "\n  - ".join(iss))
    return "\n\n".join(parts)[:6000] or "(aucune télémétrie disponible)"


if __name__ == "__main__":
    import sys
    print(build_context("test", sys.argv[1], json.load(open(sys.argv[2]))
                        if len(sys.argv) > 2 else {}))
