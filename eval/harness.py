#!/usr/bin/env python3
"""Eval harness: how good are AI generators at producing WORKING n8n workflows?

Grades every generated workflow on 3 levels:
  L1 STRUCTURE : parses as JSON, has non-empty nodes[] (each typed+named) and connections{}.
  L2 REAL NODES: every node type actually exists in n8n (nodes_catalog.json, 561 types).
                 Hallucinated node types = the #1 LLM failure mode on n8n.
  L3 EXECUTES  : imports and runs on a local sandbox n8n (requires n8n installed; see README).

Generators:
  * claude     — raw Claude API (baseline "no harness"). Needs ANTHROPIC_API_KEY.
  * manual:<dir> — grade any directory of {prompt_id}.json files (use this to grade
                 the n8n native AI or the Chrome extension: paste their outputs there).

Usage:
    export ANTHROPIC_API_KEY=sk-...
    python3 harness.py --generator claude --limit 10       # first 10 prompts
    python3 harness.py --generator manual:outputs/n8n_native
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import socket
import time
import urllib.request

try:
    from .tls_context import verified_tls_context
except ImportError:  # direct script execution
    from tls_context import verified_tls_context

HERE = pathlib.Path(__file__).parent
_CTX = verified_tls_context()
socket.setdefaulttimeout(240)  # borne dure: un appel LLM ne peut plus bloquer 100 min

SYSTEM = (
    "You are an expert n8n workflow engineer. Given a user's automation request, "
    "produce a complete, importable n8n workflow as JSON. Return ONLY the raw JSON "
    "object (no markdown fences, no commentary) with keys: name, nodes, connections, "
    "settings. Every node needs: parameters, name, type (exact n8n node type), "
    "typeVersion, position. Wire nodes in connections by node NAME."
)


# --------------------------------------------------------------------------- #
# Generators
# --------------------------------------------------------------------------- #
def gen_claude(prompt: str, model: str) -> str:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise SystemExit("Set ANTHROPIC_API_KEY to run the claude generator.")
    body = json.dumps({
        "model": model,
        "max_tokens": 8000,
        "system": SYSTEM,
        "messages": [{"role": "user", "content": prompt}],
    }).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=body,
        headers={"Content-Type": "application/json", "x-api-key": key,
                 "anthropic-version": "2023-06-01"},
    )
    with urllib.request.urlopen(req, timeout=180, context=_CTX) as r:
        d = json.loads(r.read())
    return "".join(b.get("text", "") for b in d.get("content", []))


def gen_openrouter(prompt: str, model: str, system: str = "", on_usage=None,
                   timeout_s: int = 120, max_tokens: int = 16000,
                   max_attempts: int = 4,
                   reasoning_effort: str | None = None,
                   on_usage_details=None) -> tuple[str, float]:
    """OpenAI-compatible generation via OpenRouter or Meta Model API.

    Returns (text, latency_seconds) — latency matters: the speed thesis is that
    a fast cheap model + the verification loop beats a slow strong one-shot.

    `on_usage(model, prompt_tokens, completion_tokens)` : appelé avec les VRAIS
    jetons consommés (pour le compteur de crédits temps réel). Optionnel.
    """
    is_meta = model == "muse-spark-1.2-contributor"
    key_name = "MODEL_API_KEY" if is_meta else "OPENROUTER_API_KEY"
    key = os.environ.get(key_name)
    if not key:
        raise SystemExit(f"Set {key_name} before running this model.")
    body = json.dumps({
        "model": model,
        ("max_completion_tokens" if is_meta else "max_tokens"): max(1, max_tokens),
        **({"reasoning": {"effort": reasoning_effort}}
           if reasoning_effort else
           ({"reasoning": {"enabled": False}} if "deepseek" in model else {})),
        # le flag anti-thinking n'existe QUE pour DeepSeek (mesuré : Moonshot
        # renvoie 400 dessus — K3 = raisonnement toujours actif, K2.7 = sans)
        "messages": ([{"role": "system", "content": system}] if system else [])
                    + [{"role": "user", "content": prompt}],
    }).encode()
    req = urllib.request.Request(
        ("https://api.meta.ai/v1/chat/completions" if is_meta else
         "https://openrouter.ai/api/v1/chat/completions"),
        data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}"},
    )
    t0 = time.time()
    last_err = ""
    for attempt in range(max(1, max_attempts)):
        try:
            req_i = urllib.request.Request(req.full_url, data=req.data,
                                           headers=dict(req.header_items()))
            with urllib.request.urlopen(req_i, timeout=max(1, timeout_s), context=_CTX) as r:
                raw = r.read().decode("utf-8", "replace")
            d = json.loads(raw)
            if d.get("error"):
                last_err = str(d["error"])[:160]
                raise ValueError(last_err)
            choices = d.get("choices") or []
            text = ((choices[0].get("message") or {}).get("content") or "") \
                if choices else ""   # content peut être null (K2.7 via OpenRouter)
            if not text.strip():
                last_err = "empty completion"
                raise ValueError(last_err)
            if on_usage:
                u = d.get("usage") or {}
                try:
                    on_usage(model, int(u.get("prompt_tokens", 0) or 0),
                             int(u.get("completion_tokens", 0) or 0))
                except Exception:  # noqa: BLE001
                    pass
            if on_usage_details:
                try:
                    on_usage_details(d.get("usage") or {})
                except Exception:  # noqa: BLE001
                    pass
            return text, time.time() - t0
        except Exception as e:  # noqa: BLE001 - network/provider flakiness
            last_err = last_err or str(e)[:160]
            if attempt + 1 >= max(1, max_attempts):
                break
            wait = 5 * (attempt + 1)
            print(f"    retry {attempt + 1}/{max(1, max_attempts) - 1} dans {wait}s "
                  f"({last_err[:80]})", flush=True)
            time.sleep(wait)
            last_err = ""
    print(f"    ÉCHEC après {max(1, max_attempts)} tentative(s)", flush=True)
    return "", time.time() - t0


# --------------------------------------------------------------------------- #
# Grading
# --------------------------------------------------------------------------- #
def _fix_json_strings(t: str) -> str:
    """Répare les malformations LLM courantes À L'INTÉRIEUR des chaînes JSON :
    retours à la ligne/tabs littéraux (invalides en JSON) et guillemets de contenu
    non échappés (heuristique : un « " » dans une chaîne qui n'est PAS suivi de
    , : } ] ou fin de ligne est du contenu, pas une fin de chaîne)."""
    out = []
    ins = False
    i, n = 0, len(t)
    while i < n:
        c = t[i]
        if ins:
            if c == "\\" and i + 1 < n:
                out.append(c); out.append(t[i + 1]); i += 2
                continue
            if c == '"':
                j = i + 1
                while j < n and t[j] in " \t":
                    j += 1
                if j >= n or t[j] in ",:}]\n":
                    ins = False
                    out.append(c)
                else:
                    out.append('\\"')          # guillemet de CONTENU non échappé
            elif c == "\n":
                out.append("\\n")
            elif c == "\t":
                out.append("\\t")
            else:
                out.append(c)
        else:
            if c == '"':
                ins = True
            out.append(c)
        i += 1
    return "".join(out)


def json_error(text: str) -> str:
    """Diagnostic lisible de la PREMIÈRE erreur JSON (position + contexte) —
    pour que « Génération incomplète » ne soit plus une boîte noire."""
    text = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(.*)```", text, re.S)
    if m:
        text = m.group(1).strip()
    start = text.find("{")
    if start < 0:
        return "aucun '{' dans la réponse"
    try:
        json.JSONDecoder().raw_decode(text[start:])
        return "?"
    except json.JSONDecodeError as e:
        ctx = text[start:][max(0, e.pos - 40):e.pos + 40].replace("\n", " ")
        return f"{e.msg} (pos {e.pos}) ...{ctx}..."


def extract_json(text: str) -> dict | None:
    text = (text or "").strip()
    # bloc ``` : match GLOUTON jusqu'à la DERNIÈRE clôture — un workflow dont une
    # chaîne contient ``` (email markdown) était coupé au milieu par le match court.
    m = re.search(r"```(?:json)?\s*(.*)```", text, re.S)
    if m:
        text = m.group(1).strip()
    start = text.find("{")
    if start < 0:
        return None
    body = text[start:]
    # échelle de réparations : brut -> virgules terminales -> chaînes malformées
    # (guillemets de contenu, retours à la ligne littéraux). Le premier qui parse gagne.
    no_trailing = re.sub(r",\s*([}\]])", r"\1", body)
    for cand in (body, no_trailing, _fix_json_strings(no_trailing)):
        try:
            obj, _ = json.JSONDecoder().raw_decode(cand)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    return None


def grade(wf: dict | None, catalog: set[str]) -> dict:
    res = {"l1_structure": False, "l2_nodes_exist": False, "unknown_nodes": [],
           "n_nodes": 0, "has_trigger": False}
    if not isinstance(wf, dict):
        return res
    nodes = wf.get("nodes")
    conns = wf.get("connections")
    if not (isinstance(nodes, list) and nodes and isinstance(conns, dict)):
        return res
    if not all(isinstance(n, dict) and n.get("type") and n.get("name") for n in nodes):
        return res
    res["l1_structure"] = True
    res["n_nodes"] = len(nodes)

    cat_lower = {c.lower() for c in catalog}
    unknown = []
    for n in nodes:
        t = str(n["type"])
        if t.lower() not in cat_lower:
            unknown.append(t)
        if "trigger" in t.lower() or "webhook" in t.lower():
            res["has_trigger"] = True
    res["unknown_nodes"] = sorted(set(unknown))
    res["l2_nodes_exist"] = not unknown
    return res


# --------------------------------------------------------------------------- #
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--generator", default="claude",
                    help="claude | manual:<dir with {prompt_id}.json outputs>")
    ap.add_argument("--model", default="claude-sonnet-5")
    ap.add_argument("--limit", type=int, default=0, help="0 = all prompts")
    ap.add_argument("--rag", type=int, default=0,
                    help="N recettes vérifiées en few-shot (0 = off)")
    ap.add_argument("--tag", default="", help="suffixe du dossier de sortie")
    args = ap.parse_args()

    prompts = json.load(open(HERE / "prompts.json"))
    if args.limit:
        prompts = prompts[: args.limit]
    catalog = set(json.load(open(HERE / "nodes_catalog.json")))

    gen_name = args.generator.split(":")[0]
    if gen_name == "openrouter":  # openrouter:deepseek/deepseek-v4-flash
        or_model = args.generator.split(":", 1)[1]
        outdir = HERE / "outputs" / (or_model.replace("/", "_").replace(":", "-")
                                     + (f"-{args.tag}" if args.tag else ""))
    else:
        outdir = HERE / "outputs" / (gen_name if gen_name != "manual"
                                     else args.generator.split(":", 1)[1])
    outdir.mkdir(parents=True, exist_ok=True)

    retrieve_recipes = None
    if args.rag:
        from recipe_library import retrieve, as_prompt
        retrieve_recipes = lambda ask: as_prompt(retrieve(ask, args.rag))  # noqa: E731

    knowledge = ""
    kp = HERE / "knowledge_pack.txt"
    if kp.exists():
        knowledge = kp.read_text()  # same harness as v2 -> fair A/B

    latencies = []
    rows = []
    for p in prompts:
        pid = p["id"]
        raw_path = outdir / f"{pid}.txt"
        if gen_name == "claude":
            if raw_path.exists():
                raw = raw_path.read_text()
            else:
                print(f"  generating {pid}: {p['title'][:60]}")
                raw = gen_claude(p["prompt"], args.model)
                raw_path.write_text(raw)
                time.sleep(1.0)
        elif gen_name == "openrouter":
            if raw_path.exists():
                raw = raw_path.read_text()
            else:
                print(f"  generating {pid} via {or_model}: {p['title'][:50]}")
                rag_block = ""
                if retrieve_recipes:
                    recipes = retrieve_recipes(p["prompt"])
                    if recipes:
                        rag_block = ("\n\n=== EXEMPLES DE WORKFLOWS VÉRIFIÉS "
                                     "SIMILAIRES (inspire-toi des patterns de "
                                     "câblage et de nodes) ===\n" + recipes)
                prompt = (f"{SYSTEM}\n\n{knowledge}{rag_block}\n\n"
                          f"=== DEMANDE UTILISATEUR ===\n"
                          f"{p['prompt']}\n\nRéponds avec UNIQUEMENT le JSON du workflow.")
                raw, dt = gen_openrouter(prompt, or_model)
                latencies.append(dt)
                print(f"    {dt:.1f}s")
                raw_path.write_text(raw)
        else:  # manual: grade pre-existing files
            f_json = outdir / f"{pid}.json"
            f_txt = raw_path
            if f_json.exists():
                raw = f_json.read_text()
            elif f_txt.exists():
                raw = f_txt.read_text()
            else:
                continue

        wf = extract_json(raw)
        g = grade(wf, catalog)
        if g["l1_structure"]:
            (outdir / f"{pid}.json").write_text(json.dumps(wf, indent=1))
        rows.append({"id": pid, "title": p["title"][:60], **g})

    if not rows:
        raise SystemExit("No outputs to grade (manual dir empty?).")

    n = len(rows)
    l1 = sum(r["l1_structure"] for r in rows)
    l2 = sum(r["l2_nodes_exist"] for r in rows)
    print("\n" + "=" * 62)
    print(f"EVAL — generator: {args.generator}   ({n} prompts)")
    print("=" * 62)
    print(f"L1 structure valide       : {l1}/{n}  ({l1/n:.0%})")
    print(f"L2 nodes existants (100%) : {l2}/{n}  ({l2/n:.0%})")
    if latencies:
        import statistics
        print(f"LATENCE génération        : médiane {statistics.median(latencies):.1f}s"
              f"  (min {min(latencies):.1f}s / max {max(latencies):.1f}s)")
    halluc = [r for r in rows if r["l1_structure"] and r["unknown_nodes"]]
    if halluc:
        print(f"\nNodes HALLUCINÉS ({len(halluc)} workflows):")
        for r in halluc[:12]:
            print(f"  {r['id']}: {', '.join(r['unknown_nodes'][:4])}")
    json.dump(rows, open(outdir / "_results.json", "w"), indent=1)
    print(f"\ndétail -> {outdir}/_results.json")
    print("L3 (exécution sandbox): voir README — étape suivante.")


if __name__ == "__main__":
    main()
