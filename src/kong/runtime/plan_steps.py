"""Structured step verification, using the same version/readback rules as completion."""
from kong.contracts import Criterion
from kong.runtime.completion import read_evidence
from kong.runtime.evidence import fresh
from kong.runtime.gates import subset


def step_problems(step, ids, state, history, workspace):
    requirement = step.requirements
    if requirement is None:
        return []  # Legacy/reported steps never acquire a verified label.
    selected = [(i, o) for i, o in enumerate(history.observations) if o.action_id in ids]
    if not ids or len(set(ids)) != len(ids) or len(selected) != len(ids):
        return ["Step requires known, distinct observation IDs."]
    criterion = Criterion(id=step.id, description=step.title, kind="tool_success",
                          tool_name=requirement.tool_name, evidence_scope=requirement.evidence_scope,
                          artifact_paths=requirement.artifact_paths if requirement.evidence_scope == "current" else [])
    for index, observation in selected:
        if (not observation.success or observation.outcome_unknown or not observation.dispatched
                or observation.evidence_version != 2
                or observation.action.name != requirement.tool_name
                or observation.action.arguments.get("operation", "run") != requirement.operation
                or not subset(observation.action.arguments, requirement.arguments_match)):
            return ["Step evidence does not match its approved tool, operation and target arguments."]
        if state.plan:
            approval_turn = max((e.turn for e in history.events if e.type == "human"
                and e.payload.get("command") == "approve" and e.payload.get("revision") == state.plan.revision), default=None)
            if approval_turn is None or observation.turn <= approval_turn:
                return ["Step evidence must be produced after approval of this exact plan revision."]
            if any(s.id != step.id and s.verification == "verified" and observation.action_id in s.evidence_ids
                   for s in state.plan.steps):
                return ["An observation already credited to another verified step cannot complete this step."]
        if requirement.evidence_scope == "current" and not fresh(criterion, history, index, workspace, state):
            return ["Step evidence is stale or lacks current artifact version binding."]
    for path in requirement.required_reads:
        evidence = read_evidence(path, state, history, workspace, final=requirement.require_readback)
        if not evidence or not set(evidence) <= set(ids):
            return ["Step requires selected current read/readback evidence for " + path]
    return []
