#!/usr/bin/env python3
"""DEPLOY MODULE — push a verified workflow into a client's n8n, hands-free.

The product brick for "la personne n'a rien à faire":
  1. setup_owner()   — (sandbox/demo only) initialize a fresh n8n + mint an API key
                       the way a client would hand us theirs.
  2. deploy()        — POST the verified workflow via the PUBLIC API (the same
                       API any n8n cloud/self-hosted client exposes), activate it.
  3. trigger_test()  — if the workflow starts with a webhook, fire it in PRODUCTION
                       and read the execution result: the client sees a green ✅,
                       not a promise.

Usage (demo against our server sandbox):
    python3 deploy.py setup                          # owner + API key -> .n8n_server_key
    python3 deploy.py push outputs/<dir>/p001.json   # deploy + activate + test
"""

from __future__ import annotations

import json
import pathlib
import sys
import time
import urllib.request

try:
    from .tls_context import verified_tls_context
except ImportError:  # direct script execution
    from tls_context import verified_tls_context

HERE = pathlib.Path(__file__).parent
BASE = "http://127.0.0.1:5679"
KEY_FILE = HERE.parent / ".n8n_server_key"
_CTX = verified_tls_context()

OWNER = {"email": "eval@n8n-verified.local", "firstName": "Eval",
         "lastName": "Owner", "password": "EvalOwner123!"}


def req(method: str, path: str, body=None, headers=None, cookie=None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json", **(headers or {})}
    if cookie:
        h["Cookie"] = cookie
    r = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=30, context=_CTX) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw.strip() else {}), \
                resp.headers.get("Set-Cookie", "")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(raw or "{}"), ""
        except json.JSONDecodeError:
            return e.code, {"raw": raw[:300]}, ""


def setup() -> None:
    # 1) owner setup (fresh instance only)
    st, d, _ = req("POST", "/rest/owner/setup", OWNER)
    print(f"owner setup: HTTP {st}")
    # 2) login -> session cookie
    st, d, cookie = req("POST", "/rest/login",
                        {"emailOrLdapLoginId": OWNER["email"],
                         "password": OWNER["password"]})
    cookie = cookie.split(";")[0]
    print(f"login: HTTP {st} cookie={'oui' if cookie else 'NON'}")
    # 3) mint an API key (what a real client does in Settings > API)
    st, d, _ = req("POST", "/rest/api-keys",
                   {"label": "n8n-verified-deploy", "expiresAt": None,
                    "scopes": ["workflow:create", "workflow:read", "workflow:update",
                               "workflow:activate", "workflow:list",
                               "execution:read", "execution:list"]},
                   cookie=cookie)
    key = (d.get("data") or d).get("rawApiKey") or (d.get("data") or d).get("apiKey")
    if not key:
        print(f"api-key: HTTP {st} réponse={json.dumps(d)[:300]}")
        sys.exit(1)
    KEY_FILE.write_text(key)
    print(f"API key créée -> {KEY_FILE}")


def api(method: str, path: str, body=None):
    key = KEY_FILE.read_text().strip()
    return req(method, "/api/v1" + path, body, headers={"X-N8N-API-KEY": key})


def push(wf_path: str) -> None:
    wf = json.load(open(wf_path))
    payload = {"name": wf.get("name") or "n8n-verified deploy",
               "nodes": wf["nodes"], "connections": wf["connections"],
               "settings": wf.get("settings") or {}}
    st, d, _ = api("POST", "/workflows", payload)
    wid = (d.get("data") or d).get("id")
    print(f"push: HTTP {st} -> workflow id {wid}")
    if not wid:
        print(json.dumps(d)[:400])
        sys.exit(1)

    st, d, _ = api("POST", f"/workflows/{wid}/activate")
    active = st == 200
    print(f"activate: HTTP {st} ({'ACTIF' if active else json.dumps(d)[:200]})")

    # webhook-triggered? fire a production test
    hooks = [n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.webhook"]
    if active and hooks:
        p = (hooks[0].get("parameters") or {}).get("path") or ""
        method = ((hooks[0].get("parameters") or {}).get("httpMethod") or "GET")
        url = f"/webhook/{p}"
        time.sleep(1.5)
        st, d, _ = req(method if isinstance(method, str) else "POST", url,
                       {"test": True} if method != "GET" else None)
        print(f"test webhook {url}: HTTP {st}")
        time.sleep(1.5)
        st, d, _ = api("GET", f"/executions?workflowId={wid}&limit=1")
        ex = ((d.get("data") or [{}]) or [{}])[0]
        print(f"exécution en prod: status={ex.get('status')} "
              f"(id {ex.get('id')}) -> {'✅ VÉRIFIÉ EN PRODUCTION' if ex.get('status')=='success' else ex}")


if __name__ == "__main__":
    if sys.argv[1] == "setup":
        setup()
    else:
        push(sys.argv[2])
