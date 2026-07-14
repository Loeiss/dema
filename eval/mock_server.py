#!/usr/bin/env python3
"""Local mock of external services so sandboxed workflows can run PAST the
credential boundary.

Speaks just enough of each dialect:
  * OpenAI-compatible : POST /v1/chat/completions, /v1/embeddings, GET /v1/models
  * Gemini            : POST /v1beta/models/<m>:generateContent
  * Ollama            : POST /api/chat, /api/generate, GET /api/tags
  * anything else     : 200 {"ok": true, "echo": {...}}   (HTTP Request nodes)

Every LLM answer returns a short JSON-ish text so downstream parsing nodes have
something to chew on. Runs on 127.0.0.1 only.
"""

from __future__ import annotations

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 4545
LLM_TEXT = '{"ok": true, "summary": "mock response from eval sandbox", "items": ["a", "b"]}'

HTML_PAGE = """<!DOCTYPE html><html><head><title>Eval Mock Page</title></head><body>
<h1>Welcome</h1>
<form action="/user/login" method="post" id="user-login-form">
  <input type="text" name="name" />
  <input type="password" name="pass" />
  <input type="hidden" name="form_build_id" value="form-EVALMOCK123456789" />
  <input type="hidden" name="form_id" value="user_login_form" />
  <input type="submit" value="Log in" />
</form>
<div class="content"><ul>
  <li class="item">Carrots - 1kg</li><li class="item">Potatoes - 2kg</li>
  <li class="item">Leeks - 500g</li>
</ul></div></body></html>"""

DAV_XML = """<?xml version="1.0"?>
<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns" xmlns:nc="http://nextcloud.org/ns">
  <d:response><d:href>/remote.php/dav/files/user/projects/</d:href>
    <d:propstat><d:prop><oc:fileid>10001</oc:fileid></d:prop>
      <d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>
  <d:response><d:href>/remote.php/dav/files/user/projects/report.pdf</d:href>
    <d:propstat><d:prop><oc:fileid>10002</oc:fileid></d:prop>
      <d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>
</d:multistatus>"""


def want_fmt(path: str) -> str:
    m = re.search(r"__fmt=(\w+)", path)
    return m.group(1) if m else ""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):  # silence
        pass

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_raw(self, text: str, ctype: str, code=200):
        body = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _maybe_fmt(self) -> bool:
        """Serve format-aware echo if __fmt is requested. True if handled."""
        f = want_fmt(self.path)
        if f in ("html", "string", "text"):
            self._send_raw(HTML_PAGE, "text/html; charset=utf-8")
            return True
        if f == "xml":
            self._send_raw(DAV_XML, "application/xml; charset=utf-8", code=207)
            return True
        return False

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            return json.loads(raw)
        except Exception:
            return {"raw": raw.decode("utf-8", "replace")[:200]}

    def _qdrant(self, body=None) -> bool:
        """Qdrant REST dialect: everything under /collections."""
        if "/collections" not in self.path:
            return False
        p = self.path
        if "/points/search" in p or "/points/query" in p:
            pts = [{"id": 1, "version": 0, "score": 0.9,
                    "payload": {"content": LLM_TEXT, "metadata": {}},
                    "vector": None}]
            res = {"points": pts} if "/query" in p else pts
            self._send({"result": res, "status": "ok", "time": 0.001})
            return True
        if "/points" in p:
            self._send({"result": {"operation_id": 0, "status": "completed"},
                        "status": "ok", "time": 0.001})
            return True
        # collection info / create / exists
        self._send({"result": {"status": "green", "points_count": 1,
                               "config": {"params": {"vectors": {"size": 32,
                                                                 "distance": "Cosine"}}}},
                    "status": "ok", "time": 0.001})
        return True

    def do_GET(self):
        if self._maybe_fmt():
            return
        if self._qdrant():
            return
        if self.path.startswith("/v1/models"):
            return self._send({"object": "list",
                               "data": [{"id": "gpt-4o-mini", "object": "model"}]})
        if self.path.startswith("/api/tags"):
            return self._send({"models": [{"name": "llama3", "model": "llama3"}]})
        return self._send({"ok": True, "echo": {"path": self.path, "method": "GET"}})

    def do_POST(self):
        if self._maybe_fmt():
            return
        if self._qdrant():
            return
        body = self._body()
        p = self.path
        if "/messages" in p and "chat" not in p:  # Anthropic Messages API
            return self._send({
                "id": "msg-eval", "type": "message", "role": "assistant",
                "model": body.get("model", "claude-3-5-sonnet"),
                "content": [{"type": "text", "text": LLM_TEXT}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 10, "output_tokens": 20},
            })
        if "/rerank" in p:  # Cohere rerank
            docs = body.get("documents", [])
            return self._send({"results": [{"index": i, "relevance_score": 0.9}
                                           for i in range(len(docs) or 1)]})
        if "/responses" in p:  # OpenAI Responses API (lmChatOpenAi >= 1.3)
            return self._send({
                "id": "resp-eval", "object": "response", "created_at": 0,
                "status": "completed", "model": body.get("model", "gpt-5-mini"),
                "output": [{"type": "message", "id": "msg-eval", "status": "completed",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": LLM_TEXT,
                                         "annotations": []}]}],
                "output_text": LLM_TEXT,
                "usage": {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30},
            })
        if "/chat/completions" in p:
            return self._send({
                "id": "chatcmpl-eval", "object": "chat.completion", "created": 0,
                "model": body.get("model", "gpt-4o-mini"),
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": LLM_TEXT}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            })
        if "/embeddings" in p:
            inp = body.get("input", [""])
            n = len(inp) if isinstance(inp, list) else 1
            return self._send({
                "object": "list", "model": body.get("model", "text-embedding-3-small"),
                "data": [{"object": "embedding", "index": i, "embedding": [0.01] * 32}
                         for i in range(n)],
                "usage": {"prompt_tokens": 5, "total_tokens": 5},
            })
        if re.search(r":generateContent|:streamGenerateContent", p):
            return self._send({
                "candidates": [{"content": {"role": "model",
                                            "parts": [{"text": LLM_TEXT}]},
                                "finishReason": "STOP", "index": 0}],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 20},
            })
        if p.startswith("/api/chat"):
            return self._send({"model": "llama3", "created_at": "2026-06-30T12:00:00Z",
                               "message": {"role": "assistant", "content": LLM_TEXT},
                               "done": True, "done_reason": "stop"})
        if p.startswith("/api/generate"):
            return self._send({"model": "llama3", "response": LLM_TEXT, "done": True})
        return self._send({"ok": True, "echo": {"path": p, "body": body}})

    def do_PROPFIND(self):  # WebDAV (Nextcloud & co) — always XML multistatus
        self._send_raw(DAV_XML, "application/xml; charset=utf-8", code=207)

    do_PUT = do_POST
    do_PATCH = do_POST
    do_DELETE = do_GET


if __name__ == "__main__":
    print(f"mock server on 127.0.0.1:{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
