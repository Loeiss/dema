#!/usr/bin/env python3
"""REAL-MODE RUN — execute a verified workflow with NO mocks: real public APIs,
real LLM (client's OpenRouter key), real shell, real output files.

Differences vs executor.py (sandbox verification):
  - NO http rerouting, NO trigger payload mocks beyond swapping schedule->manual
  - the LLM credential points at the REAL OpenRouter
  - executeCommand runs for real
The workflow must already be verified (RUNS-CLEAN in sandbox) before real mode.

Usage: python3 real_run.py <path/to/workflow.json>
"""

from __future__ import annotations

import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).parent
SANDBOX = HERE.parent / "sandbox"
DB = SANDBOX / ".n8n" / "database.sqlite"
ENV = {**os.environ,
       "N8N_USER_FOLDER": str(SANDBOX),
       "N8N_DIAGNOSTICS_ENABLED": "false",
       "N8N_LOG_LEVEL": "warn",
       "N8N_BLOCK_ENV_ACCESS_IN_NODE": "false",
       "N8N_RESTRICT_FILE_ACCESS_TO": "/private/tmp;/tmp"}

REAL_KEY = (HERE.parent / ".env").read_text().split("OPENROUTER_API_KEY=")[1].split()[0]
REAL_CRED = [{"id": "REALCREDOROUTER", "name": "Real OpenRouter",
              "type": "openRouterApi",
              "data": {"apiKey": REAL_KEY, "url": "https://openrouter.ai/api/v1"}},
             {"id": "REALCREDOPENAI0", "name": "Real OpenRouter (openai-compat)",
              "type": "openAiApi",
              "data": {"apiKey": REAL_KEY, "url": "https://openrouter.ai/api/v1"}}]


def n8n(*cmd, timeout=600):
    p = subprocess.run(["npx", "-y", "n8n", *cmd], env=ENV, cwd=HERE,
                       capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout + p.stderr


def main() -> None:
    wf = json.load(open(sys.argv[1]))

    # schedule/manual start only (real webhooks need a server); keep the graph real
    for n in wf["nodes"]:
        t = n["type"].lower()
        if "scheduletrigger" in t or "cron" in t:
            n["type"] = "n8n-nodes-base.manualTrigger"
            n["parameters"] = {}
        # LLM nodes -> REAL OpenRouter, with the credential TYPE the node expects
        if "lmchatopenrouter" in t:
            n["credentials"] = {"openRouterApi": {"id": "REALCREDOROUTER",
                                                  "name": "Real OpenRouter"}}
        elif "lmchatopenai" in t or t.endswith(".openai"):
            n["credentials"] = {"openAiApi": {"id": "REALCREDOPENAI0",
                                              "name": "Real OpenRouter (openai-compat)"}}

    wf["id"] = "REALRUN0OBSERV01"
    wf["active"] = False
    wf["name"] = "REAL observatoire"
    staged = HERE / "outputs" / "observ_t1" / "_real_staged.json"
    staged.write_text(json.dumps(wf))

    creds = HERE / "outputs" / "observ_t1" / "_real_creds.json"
    creds.write_text(json.dumps(REAL_CRED))
    n8n("import:credentials", f"--input={creds}")

    rc, out = n8n("import:workflow", f"--input={staged}")
    print("import:", "ok" if "success" in out.lower() else out[-200:], flush=True)

    # DB-watched real execution (up to 10 min: real APIs + LLM)
    before = 0
    try:
        con = sqlite3.connect(DB)
        before = con.execute("SELECT COALESCE(MAX(id),0) FROM execution_entity "
                             "WHERE workflowId='REALRUN0OBSERV01'").fetchone()[0]
        con.close()
    except Exception:  # noqa: BLE001
        pass
    proc = subprocess.Popen(["npx", "-y", "n8n", "execute", "--id=REALRUN0OBSERV01"],
                            env=ENV, cwd=HERE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    status = "hang"
    t0 = time.time()
    while time.time() - t0 < 600:
        time.sleep(4)
        try:
            con = sqlite3.connect(DB)
            row = con.execute(
                "SELECT status FROM execution_entity WHERE workflowId="
                "'REALRUN0OBSERV01' AND id>? ORDER BY id DESC LIMIT 1",
                (before,)).fetchone()
            con.close()
            if row and row[0] and row[0] != "running":
                status = row[0]
                break
        except Exception:  # noqa: BLE001
            pass
    if proc.poll() is None:
        proc.terminate()
    print(f"EXÉCUTION RÉELLE: {status}", flush=True)

    outdir = pathlib.Path("/tmp/observatoire")
    if outdir.exists():
        for f in sorted(outdir.iterdir()):
            print(f"  produit: {f} ({f.stat().st_size} octets)", flush=True)
    else:
        print("  (aucun fichier produit)", flush=True)


if __name__ == "__main__":
    main()
