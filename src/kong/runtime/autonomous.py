"""Evidence checks for AUTO tasks without a caller-supplied answer sheet.

The model owns task-specific reasoning. The host checks actual final file reads,
freshness and JSON syntax, without manufacturing expected business values.
"""
from kong.runtime.acceptance import path_key
from kong.runtime.completion import read_evidence, stable_bytes
from kong.runtime.evidence import verified_pass


def enabled(state):
    return (state.mode.value == "auto" and state.completion_scope == "autonomous"
            and not state.success_criteria and state.completion_contract is None)


@verified_pass("rows", workspace_arg=2)
def results(state, history, workspace):
    if not enabled(state):
        return []
    epoch = max((i for i, event in enumerate(history.events) if event.type == "human"
                 and event.payload.get("command") == "input_goal"), default=-1)
    steering = max((i for i, event in enumerate(history.events) if event.type == "human"
                    and event.payload.get("command") in {"input_goal", "input_constraint"}), default=-1)
    current = ({event.payload.get("action_id") for event in history.events[epoch + 1:]
                if event.type == "action_intent"} if epoch >= 0 else None)
    current_checks = {event.payload.get("action_id") for event in history.events[steering + 1:]
                      if event.type == "action_intent"} if steering >= 0 else None
    artifacts = {}
    for observation in history.observations:
        if (not observation.success or observation.action.name not in {"write_file", "patch_file"}
                or current is not None and observation.action_id not in current):
            continue
        value = observation.action.arguments.get("path")
        if not isinstance(value, str):
            continue
        try:
            path = workspace.resolve(value).relative_to(workspace.root).as_posix()
        except (OSError, ValueError):
            continue
        artifacts[path_key(path)] = path
    rows = []
    for path in artifacts.values():
        issues = []
        ids = read_evidence(path, state, history, workspace, final=True, issues=issues)
        if ids and current_checks is not None and not set(ids) <= current_checks:
            ids = []
            issues.append({"code": "auto.read_after_user_input_required", "path": path})
        if ids and path.lower().endswith(".json"):
            import json
            from kong.runtime.gates import invalid_constant, unique_object
            try:
                json.loads(stable_bytes(workspace, path).decode("utf-8-sig"),
                           object_pairs_hook=unique_object, parse_constant=invalid_constant)
            except (OSError, ValueError, UnicodeError, RecursionError):
                ids = []
                issues.append({"code": "auto.invalid_json", "path": path})
        if ids and path.lower().endswith(".svg"):
            import xml.etree.ElementTree as ET
            try:
                root = ET.fromstring(stable_bytes(workspace, path))
                if root.tag != "{http://www.w3.org/2000/svg}svg":
                    raise ValueError("Expected SVG root with its XML namespace")
            except (OSError, ValueError, ET.ParseError):
                ids = []
                issues.append({"code": "auto.invalid_svg", "path": path})
        rows.append({"scope": "autonomous", "id": "auto:readback:" + path,
                     "kind": "auto_readback", "path": path, "verified": bool(ids),
                     "description": "Read and inspect final file: " + path,
                     "evidence_ids": ids, "issues": issues})
    return rows
