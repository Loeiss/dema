from __future__ import annotations

import importlib.util
import json
import pathlib
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from eval.automation_ir import AutomationIR, AutomationStep, Effect, StepKind

ROOT = pathlib.Path(__file__).parent.parent


def _server():
    spec = importlib.util.spec_from_file_location("srv_mini_routes", ROOT / "site" / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _post(base, path, body, cookie=None):
    request = Request(
        f"{base}{path}", data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", **(cookie or {})},
    )
    with urlopen(request, timeout=5) as response:  # nosec B310: loopback test server
        return response.status, json.loads(response.read())


def _spec():
    return {
        "name": "Journal", "tables": [{
            "table_id": "messages", "label": "Messages", "source_step": "read_messages",
            "source_path": ["rows"], "primary_key": "message_id",
            "columns": [{"key": "message_id", "label": "Message", "type": "string"}],
        }],
        "views": [{
            "view_id": "messages_table", "label": "Messages", "type": "table",
            "table_id": "messages", "fields": ["message_id"],
        }],
    }


class Graphs:
    def __init__(self):
        self.calls = []

    def graph_automation(self, workspace, graph):
        self.calls.append((workspace, graph))
        if graph != "owned-graph":
            raise LookupError
        return AutomationIR("build-1", (AutomationStep(
            step_id="read_messages", kind=StepKind.CODE, effect=Effect.READ,
            provider="isolated_code", runtime="python", runtime_version="1.0.0",
            source="print('{}')", inputs={},
        ),))


class Apps:
    def __init__(self):
        self.published = []

    def publish(self, workspace, graph, compiled):
        self.published.append((workspace, graph, compiled))
        return {"app_id": "app-1", "runtime_ready": True}

    def list_apps(self, workspace):
        return [{"id": "app-1", "name": "Journal"}] if workspace == "workspace-1" else []

    def render_view(self, workspace, app, view):
        if (workspace, app, view) != ("workspace-1", "app-1", "messages_table"):
            raise RuntimeError
        return {"view_id": view, "type": "table", "fields": ["message_id"], "rows": []}

    def describe_app(self, workspace, app):
        if (workspace, app) != ("workspace-1", "app-1"):
            raise RuntimeError
        return {"app_id": app, "name": "Journal", "state": "active", "views": []}


def test_routes_publish_list_and_render_only_in_session_workspace(monkeypatch):
    srv, graphs, apps = _server(), Graphs(), Apps()
    monkeypatch.setattr(srv, "_automation_store", lambda: graphs)
    monkeypatch.setattr(srv, "_mini_software_store", lambda: apps)
    monkeypatch.setattr(srv, "current_session", lambda token: {
        "user_id": "u1", "workspace_id": "workspace-1", "email": "a@test", "name": "A",
    } if token == "session-token" else None)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    cookie = {"Cookie": f"{srv.SESSION_COOKIE}=session-token"}
    try:
        status, payload = _post(base, "/api/mini-software/publish", {
            "automation_id": "owned-graph", "spec": _spec(),
        }, cookie)
        assert status == 200 and payload["app"]["app_id"] == "app-1"
        assert graphs.calls == [("workspace-1", "owned-graph")]
        assert apps.published[0][0:2] == ("workspace-1", "owned-graph")

        _, listed = _post(base, "/api/mini-software/list", {}, cookie)
        assert listed["apps"] == [{"id": "app-1", "name": "Journal"}]
        _, described = _post(base, "/api/mini-software/describe", {
            "app_id": "app-1",
        }, cookie)
        assert described["app"]["name"] == "Journal"
        _, rendered = _post(base, "/api/mini-software/view", {
            "app_id": "app-1", "view_id": "messages_table",
        }, cookie)
        assert rendered["view"]["rows"] == []

        with pytest.raises(HTTPError) as unauthenticated:
            _post(base, "/api/mini-software/list", {})
        assert unauthenticated.value.code == 401
        with pytest.raises(HTTPError) as foreign:
            _post(base, "/api/mini-software/publish", {
                "automation_id": "foreign-graph", "spec": _spec(),
            }, cookie)
        assert foreign.value.code == 404
    finally:
        httpd.shutdown()
        httpd.server_close()
