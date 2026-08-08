"""Deterministic repairs for proven data-flow contract defects.

Every repair is paired with a conservative detector from :mod:`dataflow_lint` and
abstains whenever the intended value cannot be inferred uniquely.
"""
from __future__ import annotations

import copy
import re

from dataflow_lint import canonical_field_defects, unmerged_input_defects


def _replace_strings(value, replacements: dict[str, str]):
    if isinstance(value, dict):
        return {key: _replace_strings(child, replacements)
                for key, child in value.items()}
    if isinstance(value, list):
        return [_replace_strings(child, replacements) for child in value]
    if isinstance(value, str):
        for needle, replacement in replacements.items():
            value = re.sub(re.escape(needle) + r"(?!\w)",
                           lambda _match: replacement, value)
    return value


def fix_canonical_field_refs(wf: dict) -> int:
    """Replace only uniquely provable spelling variants in field references."""
    by_node: dict[str, dict[str, str]] = {}
    for defect in canonical_field_defects(wf):
        by_node.setdefault(str(defect["node"]), {})[
            str(defect["_needle"])
        ] = str(defect["_replacement"])
    changed = 0
    for node in wf.get("nodes") or []:
        replacements = by_node.get(str(node.get("name") or ""))
        if not replacements:
            continue
        before = copy.deepcopy(node.get("parameters") or {})
        after = _replace_strings(before, replacements)
        if after != before:
            node["parameters"] = after
            changed += 1
    return changed


def _unique_name(base: str, names: set[str]) -> str:
    if base not in names:
        return base
    index = 2
    while f"{base} {index}" in names:
        index += 1
    return f"{base} {index}"


def fix_unmerged_code_inputs(wf: dict) -> int:
    """Insert one explicit Merge(append) before each proven multi-input aggregator."""
    defects = unmerged_input_defects(wf)
    if not defects:
        return 0
    nodes = wf.setdefault("nodes", [])
    connections = wf.setdefault("connections", {})
    names = {str(node.get("name") or "") for node in nodes}
    ids = {str(node.get("id") or "") for node in nodes if node.get("id")}
    changed = 0
    for defect in defects:
        target = str(defect["node"])
        parents = list(defect["parents"])
        target_node = next((node for node in nodes if node.get("name") == target), None)
        if target_node is None:
            continue
        merge_name = _unique_name(f"Fusion données pour {target}", names)
        merge_id_base = "flux-data-merge"
        merge_index = 1
        while f"{merge_id_base}-{merge_index}" in ids:
            merge_index += 1
        merge_id = f"{merge_id_base}-{merge_index}"
        position = target_node.get("position") or [0, 0]
        merge_node = {
            "id": merge_id,
            "name": merge_name,
            "type": "n8n-nodes-base.merge",
            "typeVersion": 3.2,
            "position": [position[0] - 220, position[1]],
            "parameters": {"mode": "append", "numberInputs": len(parents)},
        }

        links_to_rewire: list[tuple[str, dict]] = []
        parent_index = {name: index for index, name in enumerate(parents)}
        for source, source_connections in connections.items():
            if source not in parent_index:
                continue
            for output in source_connections.get("main") or []:
                for link in output or []:
                    if not isinstance(link, dict) or link.get("node") != target:
                        continue
                    links_to_rewire.append((source, link))
        if {source for source, _link in links_to_rewire} != set(parents):
            continue
        for source, link in links_to_rewire:
            link["node"] = merge_name
            link["type"] = "main"
            link["index"] = parent_index[source]
        nodes.append(merge_node)
        connections[merge_name] = {"main": [[{
            "node": target, "type": "main", "index": 0,
        }]]}
        names.add(merge_name)
        ids.add(merge_id)
        changed += 1
    return changed


_ACTION_RESPONSE_FIELDS = {
    "messageId", "threadId", "id", "ts", "labelIds", "success", "sent",
}


def _main_predecessors(wf: dict, target: str) -> list[str]:
    """Return unique direct main-input predecessors in graph order."""
    predecessors: list[str] = []
    for source, source_connections in (wf.get("connections") or {}).items():
        for output in source_connections.get("main") or []:
            for link in output or []:
                if (isinstance(link, dict) and link.get("node") == target
                        and source not in predecessors):
                    predecessors.append(source)
    return predecessors


def _is_message_side_effect(node: dict) -> bool:
    """Mirror the post-send context detector's proven Gmail/Slack action scope."""
    node_type = str(node.get("type") or "").lower()
    params = node.get("parameters") or {}
    if node_type.endswith(".gmail"):
        return bool(params.get("sendTo") or str(params.get("operation") or "") == "send")
    if node_type.endswith(".slack"):
        return bool(params.get("select") or str(params.get("operation") or "") == "post")
    return False


def fix_post_action_context_refs(wf: dict) -> int:
    """Read business fields from the action input, not its API response.

    Gmail/Slack send nodes replace the current item with fields such as ``messageId``
    or ``ts``.  When their direct successor still reads ``$json.customer`` (or spreads
    ``$json``), the only unambiguous source is the single node that fed the action.
    Ambiguous multi-input actions are deliberately left untouched.
    """
    nodes = wf.get("nodes") or []
    by_name = {str(node.get("name") or ""): node for node in nodes}
    eligible_targets = (".code", ".googlesheets", ".gmail", ".googledrive")
    field_pattern = re.compile(r"\$json\??\.([A-Za-z_$][\w$]*)")
    changed = 0

    for target in nodes:
        target_name = str(target.get("name") or "")
        if not str(target.get("type") or "").lower().endswith(eligible_targets):
            continue
        action_parents = [name for name in _main_predecessors(wf, target_name)
                          if _is_message_side_effect(by_name.get(name) or {})]
        if len(action_parents) != 1:
            continue
        source_parents = _main_predecessors(wf, action_parents[0])
        if len(source_parents) != 1:
            continue
        source = source_parents[0]
        params = target.get("parameters") or {}
        fields = {
            match.group(1)
            for match in field_pattern.finditer(str(params))
            if match.group(1) not in _ACTION_RESPONSE_FIELDS
        }
        if not fields:
            continue
        escaped_source = source.replace("\\", "\\\\").replace("'", "\\'")
        source_json = f"$('" + escaped_source + "').item.json"

        def rewrite(value):
            if isinstance(value, dict):
                return {key: rewrite(child) for key, child in value.items()}
            if isinstance(value, list):
                return [rewrite(child) for child in value]
            if not isinstance(value, str):
                return value
            for field in sorted(fields, key=len, reverse=True):
                value = re.sub(
                    rf"\$json\??\.{re.escape(field)}(?!\w)",
                    lambda _match, replacement=f"{source_json}.{field}": replacement,
                    value,
                )
            # A Code node that builds its result with ``...$json`` must preserve the
            # same business item too, otherwise the fixed field and the returned item
            # would disagree.
            if str(target.get("type") or "").lower().endswith(".code"):
                value = re.sub(r"\.\.\.\$json\b",
                               lambda _match: f"...{source_json}", value)
            return value

        rewritten = rewrite(params)
        if rewritten != params:
            target["parameters"] = rewritten
            changed += 1
    return changed
