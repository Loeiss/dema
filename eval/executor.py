#!/usr/bin/env python3
"""Sandbox EXECUTOR v1 — the core of n8n-verified.

Verifies a generated workflow by ACTUALLY RUNNING it on a sandboxed n8n:

  1. TRANSFORM : triggers -> [Manual Trigger] -> [Code node emitting a realistic
     mock payload]. LLM nodes get EVAL CREDENTIALS pointing at a local mock server
     (OpenAI/Gemini/Ollama dialects). HTTP Request nodes are rerouted to the mock
     echo. The user's graph/logic/expressions stay untouched — that's what we test.
  2. IMPORT    : inject required id, import into the sandbox.
  3. EXECUTE   : `n8n execute` with timeout.
  4. VERDICT   : GROUND TRUTH from the sandbox SQLite DB (execution status + the
     failing node + real error message), NOT stdout parsing.

Verdicts: RUNS-CLEAN | EXTERNAL-BOUNDARY (blocked only on a service we don't mock
— config, graph sound so far) | GENERATION-FAULT | HANG | IMPORT-REJECTED.

Usage: python3 executor.py claude_sonnet
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import time

HERE_ = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE_))
from validator import validate, repair, _catalog  # noqa: E402

_CATALOG = _catalog()

HERE = pathlib.Path(__file__).parent
SANDBOX = HERE.parent / "sandbox"
DB = SANDBOX / ".n8n" / "database.sqlite"
MOCK_PORT = 4545
MOCK = f"http://127.0.0.1:{MOCK_PORT}"
ENV = {
    **os.environ,
    "N8N_USER_FOLDER": str(SANDBOX),
    "N8N_DIAGNOSTICS_ENABLED": "false",
    "N8N_VERSION_NOTIFICATIONS_ENABLED": "false",
    "N8N_LOG_LEVEL": "warn",
}

# --------------------------------------------------------------------------- #
# Trigger mocks (what each trigger would emit).
# --------------------------------------------------------------------------- #
MOCKS: dict[str, dict] = {
    "n8n-nodes-base.webhook": {
        "headers": {"content-type": "application/json"}, "params": {},
        "query": {}, "body": {"test": True, "message": "eval payload"},
    },
    "@n8n/n8n-nodes-langchain.chatTrigger": {
        "sessionId": "eval-session-1", "action": "sendMessage",
        "chatInput": "Hello, this is a test message for verification.",
    },
    "n8n-nodes-base.scheduleTrigger": {
        "timestamp": "2026-06-30T12:00:00.000Z", "Readable date": "June 30th 2026",
    },
    "n8n-nodes-base.emailReadImap": {
        "subject": "Test payload", "from": "sender@example.com",
        "to": "me@example.com", "date": "2026-06-30T12:00:00.000Z",
        "text": '{"orderId": 42, "status": "shipped"}',
        "textPlain": '{"orderId": 42, "status": "shipped"}',
        "html": '<p>{"orderId": 42, "status": "shipped"}</p>',
    },
    "n8n-nodes-base.telegramTrigger": {
        "update_id": 1, "message": {
            "message_id": 10, "from": {"id": 111, "first_name": "Eval"},
            "chat": {"id": 111, "type": "private"},
            "date": 1750000000, "text": "8 hours worked, 1h break, poured concrete",
        },
    },
    "n8n-nodes-base.microsoftOutlookTrigger": {
        "id": "msg-1", "subject": "Test mail", "bodyPreview": "hello",
        "from": {"emailAddress": {"address": "boss@corp.com", "name": "Boss"}},
        "body": {"contentType": "text", "content": "hello world"},
        "receivedDateTime": "2026-06-30T12:00:00Z",
    },
    "n8n-nodes-base.googleSheetsTrigger": {
        "row_number": 2, "Product": "Test Product",
        "SupplierURL": "https://example.com/p/1", "Cost": 10.5, "Status": "new",
    },
    "n8n-nodes-base.localFileTrigger": {
        "path": "/tmp/n8nverified_test.mp3", "event": "add",
    },
    "n8n-nodes-base.formTrigger": {
        "submittedAt": "2026-06-30T12:00:00.000Z", "formMode": "test",
        "Name": "Eval User", "Email": "eval@example.com",
    },
}
GENERIC_MOCK = {"test": True, "eval": "generic trigger payload",
                "path": "/tmp/n8nverified_test.mp3", "id": "eval-1",
                "name": "Eval Item", "url": "https://example.com/item/1"}

# Tiny valid PDF, base64 — attached as binary `data` to file-expecting mocks.
TINY_PDF_B64 = ("JVBERi0xLjQKMSAwIG9iajw8L1R5cGUvQ2F0YWxvZy9QYWdlcyAyIDAgUj4+ZW5kb2JqCjIg"
                "MCBvYmo8PC9UeXBlL1BhZ2VzL0tpZHNbMyAwIFJdL0NvdW50IDE+PmVuZG9iagozIDAgb2Jq"
                "PDwvVHlwZS9QYWdlL1BhcmVudCAyIDAgUi9NZWRpYUJveFswIDAgNjEyIDc5Ml0+PmVuZG9i"
                "agp4cmVmCjAgNAowMDAwMDAwMDAwIDY1NTM1IGYgCjAwMDAwMDAwMDkgMDAwMDAgbiAKMDAw"
                "MDAwMDA1MiAwMDAwMCBuIAowMDAwMDAwMTAxIDAwMDAwIG4gCnRyYWlsZXI8PC9TaXplIDQv"
                "Um9vdCAxIDAgUj4+CnN0YXJ0eHJlZgoxNzgKJSVFT0Y=")
BINARY_HINT = ("pdf", "file", "upload", "document", "binary", "attachment", "image")

# Eval credentials pointing at the local mock server (imported once).
EVAL_CREDS = [
    {"id": "EVALCREDOPENAI1", "name": "Eval OpenAI", "type": "openAiApi",
     "data": {"apiKey": "sk-eval", "url": f"{MOCK}/v1"}},
    {"id": "EVALCREDOLLAMA1", "name": "Eval Ollama", "type": "ollamaApi",
     "data": {"baseUrl": MOCK}},
    {"id": "EVALCREDGEMINI1", "name": "Eval Gemini", "type": "googlePalmApi",
     "data": {"apiKey": "eval", "host": MOCK}},
    {"id": "EVALCREDANTHRO1", "name": "Eval Anthropic", "type": "anthropicApi",
     "data": {"apiKey": "sk-ant-eval", "url": MOCK}},
    {"id": "EVALCREDGROQ001", "name": "Eval Groq", "type": "groqApi",
     "data": {"apiKey": "eval", "url": f"{MOCK}/openai/v1"}},
    {"id": "EVALCREDMISTRAL", "name": "Eval Mistral", "type": "mistralCloudApi",
     "data": {"apiKey": "eval", "url": f"{MOCK}/v1"}},
    {"id": "EVALCREDOROUTER", "name": "Eval OpenRouter", "type": "openRouterApi",
     "data": {"apiKey": "eval", "url": f"{MOCK}/api/v1"}},
    {"id": "EVALCREDDEEPSK1", "name": "Eval DeepSeek", "type": "deepSeekApi",
     "data": {"apiKey": "eval", "url": f"{MOCK}/v1"}},
    {"id": "EVALCREDXAI0001", "name": "Eval xAI", "type": "xAiApi",
     "data": {"apiKey": "eval", "url": f"{MOCK}/v1"}},
    {"id": "EVALCREDCOHERE1", "name": "Eval Cohere", "type": "cohereApi",
     "data": {"apiKey": "eval"}},
    {"id": "EVALCREDHF00001", "name": "Eval HF", "type": "huggingFaceApi",
     "data": {"apiKey": "eval"}},
    {"id": "EVALCREDQDRANT1", "name": "Eval Qdrant", "type": "qdrantApi",
     "data": {"apiKey": "eval", "qdrantUrl": MOCK}},
]
# Map any model/embeddings node -> the right eval credential by type substring.
CRED_FOR_NODE = [  # (node-type substring, credential type, credential id, name)
    ("anthropic", "anthropicApi", "EVALCREDANTHRO1", "Eval Anthropic"),
    ("openrouter", "openRouterApi", "EVALCREDOROUTER", "Eval OpenRouter"),
    ("deepseek", "deepSeekApi", "EVALCREDDEEPSK1", "Eval DeepSeek"),
    ("groq", "groqApi", "EVALCREDGROQ001", "Eval Groq"),
    ("mistral", "mistralCloudApi", "EVALCREDMISTRAL", "Eval Mistral"),
    ("xai", "xAiApi", "EVALCREDXAI0001", "Eval xAI"),
    ("grok", "xAiApi", "EVALCREDXAI0001", "Eval xAI"),
    ("cohere", "cohereApi", "EVALCREDCOHERE1", "Eval Cohere"),
    ("huggingface", "huggingFaceApi", "EVALCREDHF00001", "Eval HF"),
    ("ollama", "ollamaApi", "EVALCREDOLLAMA1", "Eval Ollama"),
    ("gemini", "googlePalmApi", "EVALCREDGEMINI1", "Eval Gemini"),
    ("googlepalm", "googlePalmApi", "EVALCREDGEMINI1", "Eval Gemini"),
    ("googlevertex", "googlePalmApi", "EVALCREDGEMINI1", "Eval Gemini"),
    ("azureopenai", "openAiApi", "EVALCREDOPENAI1", "Eval OpenAI"),
    ("openai", "openAiApi", "EVALCREDOPENAI1", "Eval OpenAI"),
    # generic fallback for any remaining lmChat*/embeddings* node
    ("lmchat", "openAiApi", "EVALCREDOPENAI1", "Eval OpenAI"),
    ("embeddings", "openAiApi", "EVALCREDOPENAI1", "Eval OpenAI"),
]


def is_trigger(node_type: str) -> bool:
    t = node_type.lower()
    if "manualtrigger" in t or "respondtowebhook" in t:
        return False  # respondToWebhook is a RESPONSE node, not a trigger!
    return "trigger" in t or t.endswith(".webhook") or "emailreadimap" in t


def http_expected_fmt(n: dict) -> str:
    """What response shape does this HTTP node's flow expect? (smart echo)."""
    p = n.get("parameters", {})
    fmt = (((p.get("options") or {}).get("response") or {}).get("response") or {}) \
        .get("responseFormat") or p.get("responseFormat") or ""
    if fmt in ("text", "string"):
        return "html"
    method = str(p.get("method", "")).upper()
    blob = (str(p.get("url", "")) + " " + n.get("name", "")).lower()
    if method == "PROPFIND" or "propfind" in blob or "dav" in blob:
        return "xml"
    if any(k in blob for k in ("login", "page", "html", "scrape", "website", "site")):
        return "html"
    return "json"


def transform(wf: dict) -> tuple[dict, list[str]]:
    """Mock triggers, wire eval credentials, reroute HTTP nodes to the mock."""
    notes: list[str] = []
    conns = wf.setdefault("connections", {})

    # MCP server workflows: tools connect INTO the trigger — mocking would break
    # the topology. Flag for a dedicated verification path (MCP client) later.
    if any("mcptrigger" in n["type"].lower() or ".mcp" in n["type"].lower()
           for n in wf["nodes"]):
        notes.append("MCP-TOPOLOGY")
        return wf, notes

    # respondToWebhook is meaningless once the webhook is mocked -> NoOp
    for n in wf["nodes"]:
        if "respondtowebhook" in n["type"].lower():
            n["type"] = "n8n-nodes-base.noOp"
            n["parameters"] = {}
            notes.append(f"respondToWebhook -> NoOp: {n['name']}")

    # 1) LLM credentials + HTTP rerouting on every non-trigger node
    for n in wf["nodes"]:
        t = n["type"].lower()
        for sub, ctype, cid, cname in CRED_FOR_NODE:
            if sub in t:
                n["credentials"] = {ctype: {"id": cid, "name": cname}}
                notes.append(f"cred {ctype} -> {n['name']}")
                break
        if t == "n8n-nodes-base.httprequest":
            fmt = http_expected_fmt(n)
            n.setdefault("parameters", {})["url"] = f"{MOCK}/echo?__fmt={fmt}"
            n["parameters"]["authentication"] = "none"
            n.pop("credentials", None)
            notes.append(f"http reroute ({fmt}) -> {n['name']}")
        # shell commands are environment-specific (ffmpeg/git/...) and can block
        # on prompts/stdin forever — in the sandbox we verify the GRAPH, not the
        # user's shell env. Neutralize to a fast echo that still emits stdout.
        if t == "n8n-nodes-base.executecommand":
            n.setdefault("parameters", {})["command"] = "echo eval-mock-command"
            notes.append(f"executeCommand neutralisé -> {n['name']}")
        if t == "n8n-nodes-base.git":
            n["type"] = "n8n-nodes-base.noOp"
            n["parameters"] = {}
            notes.append(f"git -> NoOp: {n['name']}")
        # vector stores pointing at local services (qdrant) -> mock
        if "qdrant" in t:
            n["credentials"] = {"qdrantApi": {"id": "EVALCREDQDRANT1",
                                              "name": "Eval Qdrant"}}
            notes.append(f"cred qdrantApi -> {n['name']}")

    # 2) Replace triggers with ManualTrigger -> mock Code nodes
    triggers = [n for n in wf["nodes"] if is_trigger(n["type"])]
    if triggers:
        new_nodes = [n for n in wf["nodes"] if not is_trigger(n["type"])]
        start_out = []
        wants_binary = any(h in json.dumps(wf).lower() for h in BINARY_HINT)
        for i, trig in enumerate(triggers):
            payload = MOCKS.get(trig["type"], GENERIC_MOCK)
            mock_name = f"Mock: {trig['name']}"[:60]
            if wants_binary:
                js = ("const payload = " + json.dumps(payload) + ";\n"
                      "return [{ json: payload, binary: { data: { data: '"
                      + TINY_PDF_B64 + "', mimeType: 'application/pdf', "
                      "fileName: 'test.pdf' } } }];")
            else:
                js = ("const payload = " + json.dumps(payload)
                      + ";\nreturn [{ json: payload }];")
            new_nodes.append({
                "parameters": {"jsCode": js},
                "name": mock_name, "type": "n8n-nodes-base.code",
                "typeVersion": 2, "position": [-2200, i * 220],
            })
            if trig["name"] in conns:
                conns[mock_name] = conns.pop(trig["name"])
            start_out.append({"node": mock_name, "type": "main", "index": 0})
            notes.append(f"trigger mocked: {trig['name']} ({trig['type']})")
        new_nodes.append({"parameters": {}, "name": "EVAL Start",
                          "type": "n8n-nodes-base.manualTrigger",
                          "typeVersion": 1, "position": [-2400, 0]})
        conns["EVAL Start"] = {"main": [start_out]}
        wf["nodes"] = new_nodes
    return wf, notes


# --------------------------------------------------------------------------- #
# Ground-truth verdict from the sandbox DB (n8n flattened execution format).
# --------------------------------------------------------------------------- #
def _resolve(arr, v):
    seen = 0
    while isinstance(v, str) and v.isdigit() and int(v) < len(arr) and seen < 8:
        v = arr[int(v)]
        seen += 1
    return v


def db_verdict(workflow_id: str) -> tuple[str, str, str]:
    """Return (status, failing_node, error_message) of the LATEST execution."""
    con = sqlite3.connect(DB)
    row = con.execute(
        "SELECT e.id, e.status FROM execution_entity e "
        "WHERE e.workflowId=? ORDER BY e.id DESC LIMIT 1", (workflow_id,)).fetchone()
    if not row:
        return "no-execution", "", ""
    eid, status = row
    if status == "success":
        return "success", "", ""
    data_row = con.execute(
        "SELECT data FROM execution_data WHERE executionId=?", (eid,)).fetchone()
    node = msg = ""
    if data_row and data_row[0]:
        try:
            arr = json.loads(data_row[0])
            for el in (arr if isinstance(arr, list) else [arr]):
                if isinstance(el, dict) and "message" in el and \
                        ("stack" in el or "level" in el or "name" in el):
                    m = _resolve(arr, el["message"])
                    if isinstance(m, str) and m and not msg:
                        msg = m[:200]
                        nd = _resolve(arr, el.get("node"))
                        if isinstance(nd, dict):
                            nm = _resolve(arr, nd.get("name"))
                            if isinstance(nm, str):
                                node = nm[:40]
        except Exception:  # noqa: BLE001
            pass
    return status, node, msg


BOUNDARY_PAT = re.compile(
    r"(credential|authenticat|401|403|econnrefused|enotfound|getaddrinfo|"
    r"connection cannot be established|certificate|quota|rate.?limit)", re.I)


def classify(status: str, msg: str, wf: dict | None = None) -> str:
    if status == "success":
        return "RUNS-CLEAN"
    if status == "running":
        return "HANG"
    if BOUNDARY_PAT.search(msg or "") or "authentifi" in (msg or "").lower():
        return "EXTERNAL-BOUNDARY"
    # opaque "has issues" refusal: compute the issues OURSELVES (full schemas).
    # If everything blocking is missing real-service credentials -> boundary.
    if wf and "has issues" in (msg or ""):
        from telemetry import config_issues
        iss = config_issues(wf)
        if iss and all(i.startswith("CRED:") for i in iss):
            return "EXTERNAL-BOUNDARY"
    return "GENERATION-FAULT"


# --------------------------------------------------------------------------- #
def n8n_execute_watched(workflow_id: str, boot_timeout: int = 90,
                        exec_timeout: int = 120) -> str:
    """Run `n8n execute` but take the verdict from the DB, not the process.

    The n8n CLI often NEVER EXITS after the execution finishes (lingering
    task-runner handles) — waiting for process exit wastes the full timeout and
    misclassifies fast failures as HANG. Instead: poll execution status in
    SQLite; kill the process as soon as a terminal status lands.
    Returns the final DB status ('success'/'error'/...) or 'hang'.
    """
    before = None
    try:
        con = sqlite3.connect(DB)
        row = con.execute("SELECT MAX(id) FROM execution_entity WHERE workflowId=?",
                          (workflow_id,)).fetchone()
        before = row[0] or 0
        con.close()
    except Exception:  # noqa: BLE001 - fresh sandbox has no tables yet
        before = 0
    proc = subprocess.Popen(["npx", "-y", "n8n", "execute", f"--id={workflow_id}"],
                            env=ENV, cwd=HERE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    deadline_boot = time.time() + boot_timeout
    deadline_exec = None
    status = "hang"
    try:
        while True:
            time.sleep(2.0)
            try:
                con = sqlite3.connect(DB)
                row = con.execute(
                    "SELECT id, status FROM execution_entity WHERE workflowId=? "
                    "AND id>? ORDER BY id DESC LIMIT 1",
                    (workflow_id, before)).fetchone()
                con.close()
            except Exception:  # noqa: BLE001
                row = None
            if row:
                if deadline_exec is None:
                    deadline_exec = time.time() + exec_timeout
                if row[1] and row[1] != "running":
                    status = row[1]
                    break
                if time.time() > deadline_exec:
                    break  # genuinely stuck mid-execution
            elif time.time() > deadline_boot:
                break  # CLI never even started the execution
            if proc.poll() is not None and row and row[1] != "running":
                status = row[1]
                break
    finally:
        if proc.poll() is None:
            proc.terminate()
            time.sleep(1.0)
            if proc.poll() is None:
                proc.kill()
    return status


def n8n(*cmd: str, timeout: int = 300) -> tuple[int, str]:
    p = subprocess.run(["npx", "-y", "n8n", *cmd], env=ENV, cwd=HERE,
                       capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout + "\n" + p.stderr)


def main() -> None:
    gen = sys.argv[1] if len(sys.argv) > 1 else "claude_sonnet"
    outdir = HERE / "outputs" / gen
    files = sorted(outdir.glob("p*.json"))  # non-recursive: staged copies live in subdirs
    stage = outdir / "_exec_staged"
    stage.mkdir(exist_ok=True)

    # test asset for file-based flows (localFileTrigger etc.)
    pathlib.Path("/tmp/n8nverified_test.mp3").write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 512)

    # mock server up
    mock = subprocess.Popen([sys.executable, str(HERE / "mock_server.py"),
                             str(MOCK_PORT)], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    time.sleep(0.8)

    # eval credentials (idempotent import)
    creds_file = stage / "_eval_creds.json"
    creds_file.write_text(json.dumps(EVAL_CREDS))
    try:
        n8n("import:credentials", f"--input={creds_file}")
    except subprocess.TimeoutExpired:
        pass

    rows = []
    try:
        for f in files:
            pid = f.stem
            print(f"--- {pid} ---", flush=True)
            wf = json.load(open(f))
            # deterministic product-grade repair FIRST (dangling connections,
            # self-connections, missing model sub-nodes...) so transform can then
            # wire eval credentials onto any synthesized node
            wf, _fixes = repair(wf, validate(wf, _CATALOG))
            if _fixes:
                print(f"  pre-repairs: {len(_fixes)}", flush=True)
            wf, notes = transform(wf)
            # post-transform cleanup: mocking triggers can orphan connections
            # pointing INTO removed trigger nodes (mid-flow waits) — drop them
            wf, _ = repair(wf, validate(wf, _CATALOG))
            if "MCP-TOPOLOGY" in notes:
                rows.append({"id": pid, "verdict": "MCP-SKIP", "node": "",
                             "detail": "MCP server workflow — needs MCP-client "
                                       "verification path (engine TODO)"})
                print("  MCP-SKIP", flush=True)
                continue
            wf["id"] = (f"EX2{pid}" + "X" * 16)[:16]
            wf["active"] = False
            wf["name"] = f"EX2 {pid}"
            staged = stage / f"{pid}.json"
            staged.write_text(json.dumps(wf))

            try:
                rc, out = n8n("import:workflow", f"--input={staged}")
                if "error" in out.lower() and "successfully imported" not in out.lower():
                    err = [l for l in out.strip().splitlines() if l.strip()][-1][:150]
                    rows.append({"id": pid, "verdict": "IMPORT-REJECTED", "node": "",
                                 "detail": err})
                    print(f"  IMPORT-REJECTED ({err})", flush=True)
                    continue
                n8n_execute_watched(wf["id"])
            except subprocess.TimeoutExpired:
                pass  # import step only; execute is DB-watched

            status, node, msg = db_verdict(wf["id"])
            # "success" n'est pas assez: un flux peut mourir en silence (IF qui
            # filtre tout) — exiger qu'au moins un node TERMINAL ait tourné
            if status == "success":
                from telemetry import execution_report
                ran = set((execution_report(wf["id"]).get("nodes") or {}).keys())
                subnode = ("lmchat", "memory", "embeddings", "outputparser",
                           "tool", "retriever", "textsplitter", "documentloader")
                sources = {s for s, o in (wf.get("connections") or {}).items()
                           if (o or {}).get("main")}
                terminals = [n2["name"] for n2 in wf["nodes"]
                             if n2["name"] not in sources
                             and not any(k in n2["type"].lower() for k in subnode)
                             and not is_trigger(n2["type"])]
                if terminals and not any(t in ran for t in terminals):
                    status, msg = "error", ("DEAD-FLOW: exécution 'réussie' mais "
                                            "aucun node terminal n'a tourné "
                                            f"(attendus: {terminals[:3]})")
            v = classify(status, msg, wf)
            if v == "GENERATION-FAULT" and "has issues" in (msg or ""):
                from telemetry import config_issues
                iss = config_issues(wf)
                if iss:  # feed the loop the ACTUAL issues, not the opaque message
                    msg = "workflow has issues: " + " | ".join(iss[:6])
            rows.append({"id": pid, "verdict": v, "node": node, "detail": msg,
                         "notes": notes})
            print(f"  {v}" + (f"  @{node}: {msg[:90]}" if msg else ""), flush=True)
    finally:
        mock.terminate()

    from collections import Counter
    counts = Counter(r["verdict"] for r in rows)
    n = len(rows)
    print("\n" + "=" * 64)
    print(f"EXECUTOR v1 — {gen}  ({n} workflows, mocks LLM+HTTP actifs)")
    print("=" * 64)
    for k, v in counts.most_common():
        print(f"  {k:<20} : {v}/{n}")
    json.dump(rows, open(outdir / "_exec_results.json", "w"), indent=1)
    print(f"détail -> {outdir}/_exec_results.json")


if __name__ == "__main__":
    main()
