import json
import hashlib

from kong.contracts import FinalResponse, History, RunState
from kong.workspace import Workspace
from kong.runtime.evidence import fresh, register_semantic_read, verified_pass
from kong.runtime.metrics import attributed
from kong.runtime.progress import ProgressGate as ProgressGate  # Public compatibility import.


def subset(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and subset(actual[k], v) for k,v in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(subset(a,b) for a,b in zip(actual, expected))
    return type(actual) is type(expected) and actual == expected


def exact_json(actual, expected):
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(exact_json(actual[k], v) for k, v in expected.items())
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(exact_json(a, b) for a, b in zip(actual, expected))
    return actual == expected


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def invalid_constant(value):
    raise ValueError("Nonstandard JSON number")


def pointer(value, path):
    try:
        for key in path[1:].split("/"):
            key = key.replace("~1", "/").replace("~0", "~")
            value = value[int(key)] if isinstance(value, list) and key.isdecimal() else value[key]
        return value
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def result_evidence(criterion, history, workspace=None, state=None):
    candidates = [(i,o) for i,o in enumerate(history.observations)
        if o.action.name == criterion.tool_name
        and (criterion.operation is None or o.action.arguments.get("operation") == criterion.operation)
        and subset(o.action.arguments, criterion.arguments_match)]
    if not candidates:
        return []
    # A newer failure or changed result supersedes earlier success for the same selector.
    index, observation = candidates[-1]
    needs_fresh = criterion.evidence_scope == "current"
    if not observation.success or needs_fresh and not fresh(criterion, history, index, workspace, state):
        return []
    if not subset(observation.output, criterion.output_match):
        return []
    for path, required in criterion.output_contains.items():
        value = pointer(observation.output, path)
        if not isinstance(value, str) or required not in value:
            return []
    return [observation.action_id]


class CompletionGate:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.file_versions = {}

    @attributed("validation_seconds")
    @verified_pass("problems")
    def check(self, state: RunState, decision: FinalResponse, history: History) -> list[str]:
        problems: list[str] = []
        self.delivery_content = None
        if decision.artifact_path:
            from kong.runtime.completion import read_evidence, stable_bytes
            try:
                path = self.workspace.resolve(decision.artifact_path).relative_to(self.workspace.root).as_posix()
                issues = []
                ids = read_evidence(path, state, history, self.workspace, final=True, issues=issues)
                if not ids or not set(ids).intersection(decision.evidence_ids):
                    reason = ", ".join(item["code"] for item in issues) or "read.id_not_bound"
                    problems.append("Artifact delivery requires fresh final read_file evidence bound in evidence_ids: " + path + " (" + reason + ")")
                else:
                    self.delivery_content = stable_bytes(self.workspace, path).decode("utf-8")
            except (OSError, ValueError, UnicodeError):
                problems.append("Artifact delivery requires an existing verified UTF-8 file inside the workspace.")
        from kong.runtime.acceptance import acceptance_problem
        missing_acceptance = acceptance_problem(state, history)
        if missing_acceptance:
            problems.append(missing_acceptance)
        from kong.runtime.autonomous import enabled, results as autonomous_results
        for row in autonomous_results(state, history, self.workspace):
            if not row["verified"]:
                problems.append("AUTO verification required: " + row["description"])
            elif not set(row["evidence_ids"]).intersection(decision.evidence_ids):
                problems.append("AUTO final evidence binding requires a current verification ID for " + row["description"])
        commands = {"input_goal", "input_constraint"} if enabled(state) else {"input_goal"}
        changed_goal = max((i for i, e in enumerate(history.events)
                            if e.type == "human" and e.payload.get("command") in commands), default=-1)
        if changed_goal >= 0 and state.requires_evidence:
            current_ids = {e.payload.get("action_id") for e in history.events[changed_goal + 1:] if e.type == "action_intent"}
            if not decision.evidence_ids or not set(decision.evidence_ids) <= current_ids:
                problems.append("Changed goals require fresh evidence produced after the goal input.")
        self.file_versions = {}
        if state.requires_evidence and not history.observations:
            problems.append("An environment task cannot complete without a successful tool observation.")
        if history.observations:
            if not history.evidence_valid(decision.evidence_ids):
                problems.append("Tool tasks require successful observation IDs as evidence.")
            if not history.observations[-1].success:
                problems.append("Last action failed; recover or ask the user instead of claiming completion.")
        elif decision.evidence_ids:
            problems.append("Unknown evidence IDs.")
        criteria = list(state.success_criteria)
        if state.plan:
            if state.plan.approved_revision != state.plan.revision:
                problems.append("Plan revision is not approved.")
            if not all(step.done for step in state.plan.steps):
                problems.append("Not all plan steps are complete.")
            from kong.runtime.plan_steps import step_problems
            for step in state.plan.steps:
                if step.requirements and (step.verification != "verified" or step_problems(
                        step, step.evidence_ids, state, history, self.workspace)):
                    problems.append("Plan step " + step.id + " lacks valid approved verification evidence.")
            criteria += state.plan.success_criteria
        for criterion in criteria:
            if criterion.kind == "tool_result":
                if not result_evidence(criterion, history, self.workspace, state):
                    problems.append(f"Criterion {criterion.id} requires the latest matching {criterion.tool_name} operation to succeed with the required result.")
                continue
            if criterion.kind == "tool_success":
                candidates = [(i,o) for i,o in enumerate(history.observations)
                              if o.action.name == criterion.tool_name]
                # A newer failed verification supersedes the earlier passing one.
                valid = bool(candidates) and candidates[-1][1].success
                if valid and criterion.evidence_scope == "current":
                    valid = fresh(criterion, history, candidates[-1][0], self.workspace, state)
                if not valid:
                    problems.append(f"Criterion {criterion.id} requires successful {criterion.tool_name}"
                                    + (" after the latest possible mutation, bound to current artifact versions." if criterion.evidence_scope == "current" else "."))
                continue
            if criterion.kind == "evidence":
                ids = decision.criteria_evidence.get(criterion.id, [])
                valid = history.evidence_valid(ids)
                if valid and criterion.evidence_scope == "current":
                    valid = all(fresh(criterion, history, index, self.workspace, state)
                                for index, observation in enumerate(history.observations) if observation.action_id in ids)
                if not valid:
                    problems.append(f"Criterion {criterion.id} needs successful environment evidence.")
                continue
            try:
                path = self.workspace.resolve(criterion.path)
                valid = path.is_file()
                if valid:
                    limit = 100_000_000 if criterion.kind == "file_exists" else 1_000_000
                    before = path.stat()
                    valid = before.st_size <= limit
                    if valid:
                        with path.open("rb") as stream:
                            data = stream.read(limit + 1)
                        after = path.stat()
                        valid = len(data) <= limit and (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)
                        if valid:
                            register_semantic_read(self.workspace, path, data)
                            self.file_versions[criterion.id] = {"path":criterion.path, "bytes":len(data),
                                "sha256":hashlib.sha256(data).hexdigest()}
                        if valid and criterion.kind != "file_exists":
                            text = data.decode("utf-8-sig" if criterion.kind == "file_json" else "utf-8")
                            if criterion.kind == "file_contains":
                                valid = criterion.contains in text.replace("\r\n", "\n").replace("\r", "\n")
                            else:
                                valid = (text == criterion.expected_text if criterion.kind == "file_equals" else
                                         exact_json(json.loads(text, object_pairs_hook=unique_object,
                                                               parse_constant=invalid_constant), criterion.json_match))
            except (OSError, ValueError, UnicodeError, RecursionError):
                valid = False
            if not valid:
                problems.append(f"Deterministic verifier failed: {criterion.id} ({criterion.description}).")
        from kong.runtime.completion import contract_results
        verified_contract = contract_results(state, history, self.workspace)
        problems.extend("Contract verifier failed: " + result["id"] + " (" + result["description"] + ")."
                        for result in verified_contract if not result["verified"])
        if state.completion_contract and state.completion_contract.allow_completion:
            final_commands = {"command:" + c.id for c in state.completion_contract.commands if c.verify_final}
            final_ids = {id_ for r in verified_contract if r["verified"]
                         and (r["kind"] == "readback" or r["id"] in final_commands) for id_ in r["evidence_ids"]}
            if not final_ids.intersection(decision.evidence_ids):
                problems.append("Contract final evidence binding requires an ID from current final readback or verification.")
            close_ids = {id_ for r in verified_contract if r["kind"] == "cleanup" and r["verified"] for id_ in r["evidence_ids"]}
            if not close_ids <= set(decision.evidence_ids):
                problems.append("Contract cleanup evidence binding requires the actual close IDs for every opened resource.")
        return problems

    @verified_pass("rows")
    def criteria_results(self, state, history, evidence):
        results = []
        criteria = [("goal", c) for c in state.success_criteria]
        if state.plan:
            criteria += [("plan", c) for c in state.plan.success_criteria]
        for scope, criterion in criteria:
            probe = RunState(goal=state.goal, success_criteria=[criterion])
            decision = FinalResponse(content="criterion check", evidence_ids=[o.action_id for o in history.observations if o.success],
                                     criteria_evidence=evidence)
            # Global completion checks do not describe this individual criterion.
            clean = History(events=history.events, observations=history.observations)
            problems = self.check(probe, decision, clean)
            verified = not any(p.startswith(("Criterion ", "Deterministic verifier")) for p in problems)
            results.append({"scope":scope, "id":criterion.id, "description":criterion.description,
                            "kind":criterion.kind, "verified":verified,
                            "artifact_version":self.file_versions.get(criterion.id),
                            "evidence_ids":result_evidence(criterion, history, self.workspace, state) if criterion.kind == "tool_result" else [],
                            "artifact_versions":{o.action_id: o.artifact_versions for o in history.observations
                                                 if o.action.name == criterion.tool_name and o.artifact_versions}})
            from kong.runtime.finalization import criterion_details
            results[-1].update(criterion_details(criterion, history, self.workspace, state, verified))
        from kong.runtime.completion import contract_results
        from kong.runtime.autonomous import results as autonomous_results
        return results + contract_results(state, history, self.workspace) + autonomous_results(state, history, self.workspace)

    def rejection_feedback(self, state, decision, history, problems):
        from kong.runtime.finalization import rejection_feedback
        return rejection_feedback(self, state, decision, history, problems)
