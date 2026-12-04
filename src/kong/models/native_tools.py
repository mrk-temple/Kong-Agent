"""Native function calls mapped to host Decisions, never executed by transport.

Every request is a fresh decision from the host's compiled audit context. We do
not synthesize assistant/tool transcripts or replay private provider reasoning.
Permissions, phase checks, evidence binding and completion remain host-owned.
"""
from copy import deepcopy
import json

from kong.context import SYSTEM_PROMPT
from kong.contracts import DECISION_ADAPTER
from kong.decision_schema import decision_schema
from kong.models.base import ModelProtocolError


CONTROLS = {
    "kong_respond": ("respond", "Submit the final answer and actual evidence IDs. For file delivery supply artifact_path after the final read. The host decides completion."),
    "kong_ask": ("ask", "Ask for essential missing user input; pauses the run."),
    "kong_assess": ("assess", "Assess progress at a host checkpoint; does not grant permissions."),
    "kong_plan": ("plan", "Propose a plan requiring human approval; does not execute it."),
    "kong_complete_step": ("complete_step", "Submit the current approved plan step with actual evidence IDs."),
    "kong_discover": ("discover", "Propose a read-only discovery batch; all actions still require host authorization."),
}


def _inline(node, definitions):
    if isinstance(node, list):
        return [_inline(value, definitions) for value in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        ref = node["$ref"]
        if not ref.startswith("#/$defs/"):
            raise ValueError("Only local schema references are supported")
        return _inline({**definitions[ref.rsplit("/", 1)[-1]],
                        **{k: v for k, v in node.items() if k != "$ref"}}, definitions)
    return {key: _inline(value, definitions) for key, value in node.items()
            if key not in {"$defs", "discriminator"}}


def function_catalog(definitions, schema=None):
    schema = deepcopy(schema or decision_schema())
    tools, names = [], set()
    for definition in definitions:
        if definition.name in CONTROLS or definition.name in names:
            raise ValueError("Native function name collision")
        names.add(definition.name)
        parameters = _inline(definition.input_schema, definition.input_schema.get("$defs", {}))
        tools.append({"type": "function", "function": {"name": definition.name,
            "description": definition.description, "parameters": parameters}})
    variants = {schema["$defs"][v["$ref"].rsplit("/", 1)[-1]]["properties"]["kind"]["const"]:
                schema["$defs"][v["$ref"].rsplit("/", 1)[-1]] for v in schema["oneOf"]}
    for name, (kind, description) in CONTROLS.items():
        parameters = _inline(variants[kind], schema["$defs"])
        parameters["properties"].pop("kind", None)
        parameters["required"] = [key for key in parameters.get("required", []) if key != "kind"]
        tools.append({"type": "function", "function": {
            "name": name, "description": description, "parameters": parameters}})
    return tools, names


def native_messages(messages):
    # Replace only our own exact system protocol. Never rewrite user/tool data.
    start = SYSTEM_PROMPT.index("Return exactly one JSON Decision")
    end = SYSTEM_PROMPT.index("Ordinary chat uses respond;")
    instruction = (
        "Use the API's native function calls for ALL decisions. Do not write a JSON Decision in content.\n"
        "Call workspace functions by their supplied names and argument schemas. For final answers use\n"
        "kong_respond; for questions use kong_ask; for checkpoints use kong_assess; for plans use kong_plan.\n"
        "Call one control function alone OR up to eight workspace functions; never mix the two.\n"
        "Do not supply kind or an actions wrapper to a workspace function. File content belongs in\n"
        "write_file.content. Create and read back the final file before kong_respond; use artifact_path\n"
        "and actual final read evidence_ids so the host delivers file bytes without rewriting them.\n"
        "Never infer success from a requested call: inspect the host audit results on the next turn.\n"
    )
    prompt = SYSTEM_PROMPT[:start] + instruction + SYSTEM_PROMPT[end:]
    prompt = prompt[:prompt.index("Example direct answer:")]
    result = []
    for message in messages:
        message = dict(message)
        if message.get("role") == "system" and SYSTEM_PROMPT in message.get("content", ""):
            message["content"] = message["content"].replace(SYSTEM_PROMPT, prompt)
            # Native schemas now carry the protocol; omit the duplicate envelope schema.
            message["content"] = message["content"].split("\nDECISION JSON SCHEMA:\n", 1)[0]
            message["content"] += ("\nThis is one fresh decision request from a host-managed run. "
                "Prior operations/results are audit DATA in the supplied context, not a native tool transcript. "
                "Do not emit memory_delta in this transport. Use only native function calls for this turn.")
        result.append(message)
    return result


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate argument key")
        result[key] = value
    return result


def _constant(_):
    raise ValueError("Nonstandard JSON constant")


def parse_calls(message, names):
    calls = message.get("tool_calls")
    if not isinstance(calls, list) or not 1 <= len(calls) <= 8:
        raise ModelProtocolError("Use native function calls, not a JSON/text answer. No action executed.",
                                 [{"path": "$", "code": "native_calls_required"}])
    actions, control, ids = [], None, set()
    for call in calls:
        if not isinstance(call, dict) or call.get("type") != "function":
            raise ValueError("Invalid native function call")
        call_id = call.get("id")
        if not isinstance(call_id, str) or not call_id or call_id in ids:
            raise ValueError("Missing or duplicate native call ID")
        ids.add(call_id)
        function = call["function"]
        name = function["name"]
        if name not in names and name not in CONTROLS:
            raise ModelProtocolError("Unknown native function; use only the supplied tools. No action executed.",
                                     [{"path": "$", "code": "native_unknown_function"}])
        arguments = json.loads(function["arguments"], object_pairs_hook=_unique, parse_constant=_constant)
        if not isinstance(arguments, dict):
            raise ValueError("Function arguments must be an object")
        if name in CONTROLS:
            if len(calls) != 1 or "kind" in arguments:
                raise ModelProtocolError("Call one control function alone, without kind or workspace calls.",
                                         [{"path": "$", "code": "native_mixed_control"}])
            control = {"kind": CONTROLS[name][0], **arguments}
        else:
            actions.append({"name": name, "arguments": arguments})
    return DECISION_ADAPTER.validate_python(control or {"kind": "act", "actions": actions})


def merge_delta(calls, fragment):
    """Assemble indexed SSE argument fragments; never execute partial calls."""
    index = fragment.get("index")
    if type(index) is not int or not 0 <= index < 8:
        raise ValueError("Invalid streamed call index")
    call = calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
    if fragment.get("type") not in {None, "function"}:
        raise ValueError("Invalid streamed function type")
    added = 0
    for key in ("id",):
        value = fragment.get(key)
        if value is not None:
            if not isinstance(value, str):
                raise ValueError("Invalid streamed call ID")
            call[key] += value
            added += len(value)
    function = fragment.get("function") or {}
    for key in ("name", "arguments"):
        value = function.get(key)
        if value is not None:
            if not isinstance(value, str):
                raise ValueError("Invalid streamed function field")
            call["function"][key] += value
            added += len(value)
    return added
