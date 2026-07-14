#!/usr/bin/env python3
"""L3: do the generated workflows actually get ACCEPTED and RUN by a real n8n?

For each outputs/<gen>/{id}.json:
  L3a IMPORT : `n8n import:workflow` on a sandboxed instance. n8n validates for
               real (node types, connections). Import rejected = generation fault.
  L3b EXECUTE: `n8n execute --id`. Errors are CATEGORIZED — a missing credential
               is EXPECTED (config, not a generation fault); an unknown node /
               bad expression / bad wiring IS a generation fault.

Usage:  python3 l3_run.py claude_sonnet
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).parent
SANDBOX = HERE.parent / "sandbox"
ENV = {
    **os.environ,
    "N8N_USER_FOLDER": str(SANDBOX),
    "N8N_DIAGNOSTICS_ENABLED": "false",
    "N8N_VERSION_NOTIFICATIONS_ENABLED": "false",
    "N8N_LOG_LEVEL": "warn",
}


def wf_id(pid: str) -> str:
    """Deterministic 16-char n8n-style workflow id per prompt."""
    return (f"EVAL{pid}" + "X" * 16)[:16]

CRED_PAT = re.compile(r"credential|authenticat|api key|oauth|no.*account", re.I)
TRIGGER_PAT = re.compile(r"(no node to start|trigger|webhook.*wait|cannot be started|"
                         r"did not return|pinned)", re.I)
GEN_FAULT_PAT = re.compile(r"(unknown node|unrecognized node|node type.*not|could not find|"
                           r"expression|invalid|missing required|cannot read|undefined|"
                           r"connection.*not found|does not exist)", re.I)


def n8n(*cmd: str, timeout: int = 300) -> tuple[int, str]:
    p = subprocess.run(["npx", "-y", "n8n", *cmd], env=ENV, cwd=HERE,
                       capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout + "\n" + p.stderr)


def categorize(out: str) -> str:
    if CRED_PAT.search(out):
        return "needs-credentials (attendu, pas une faute de génération)"
    if GEN_FAULT_PAT.search(out):
        return "GENERATION FAULT (structure/expression/node)"
    if TRIGGER_PAT.search(out):
        return "trigger-only (CLI ne peut pas le démarrer — neutre)"
    return "autre"


def main() -> None:
    gen = sys.argv[1] if len(sys.argv) > 1 else "claude_sonnet"
    outdir = HERE / "outputs" / gen
    files = sorted(outdir.glob("p*.json"))
    if not files:
        raise SystemExit(f"no workflows in {outdir}")
    SANDBOX.mkdir(exist_ok=True)

    stage = HERE / "outputs" / gen / "_staged"
    stage.mkdir(exist_ok=True)
    rows = []
    for f in files:
        pid = f.stem
        print(f"--- {pid} ---", flush=True)
        # n8n requires an id (NOT NULL); inject a deterministic one + active:false
        wf = json.load(open(f))
        wf["id"] = wf_id(pid)
        wf["active"] = False
        staged = stage / f"{pid}.json"
        staged.write_text(json.dumps(wf))

        try:
            rc, out = n8n("import:workflow", f"--input={staged}")
        except subprocess.TimeoutExpired:
            rows.append({"id": pid, "import_ok": False, "exec": None,
                         "error_class": "import timeout (>300s)"})
            print("  import: TIMEOUT", flush=True)
            continue
        imported = "successfully imported" in out.lower() or (
            rc == 0 and "error" not in out.lower())
        row = {"id": pid, "import_ok": imported, "exec": None, "error_class": None}
        if not imported:
            err = [l for l in out.strip().splitlines() if l.strip()][-1][:160]
            row["error_class"] = "IMPORT REJECTED: " + err
            print(f"  import: REJECTED ({err})", flush=True)
            rows.append(row)
            continue
        print("  import: ok", flush=True)

        try:
            rc, out = n8n("execute", f"--id={wf['id']}", timeout=180)
        except subprocess.TimeoutExpired:
            row["exec"], row["error_class"] = False, "exec timeout (>180s)"
            rows.append(row)
            print("  execute: TIMEOUT", flush=True)
            continue
        ok = rc == 0 and not re.search(r"error|failed", out, re.I)
        row["exec"] = ok
        row["error_class"] = None if ok else categorize(out)
        row["exec_tail"] = "\n".join(out.strip().splitlines()[-4:])[:400]
        print(f"  execute: {'OK' if ok else row['error_class']}", flush=True)
        rows.append(row)

    n = len(rows)
    imp = sum(r["import_ok"] for r in rows)
    exe = sum(1 for r in rows if r["exec"])
    cred = sum(1 for r in rows if r["error_class"] and "credentials" in r["error_class"])
    fault = sum(1 for r in rows if r["error_class"] and "FAULT" in r["error_class"])
    print("\n" + "=" * 62)
    print(f"L3 — {gen}  ({n} workflows)")
    print("=" * 62)
    print(f"L3a import accepté         : {imp}/{n}")
    print(f"L3b exécute sans erreur    : {exe}/{n}")
    print(f"    bloqué credentials     : {cred}  (config, attendu)")
    print(f"    FAUTE de génération    : {fault}")
    json.dump(rows, open(outdir / "_l3_results.json", "w"), indent=1)
    print(f"détail -> {outdir}/_l3_results.json")


if __name__ == "__main__":
    main()
