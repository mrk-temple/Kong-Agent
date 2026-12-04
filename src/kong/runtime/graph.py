"""LangGraph orchestration; the host controller and durable tool ledger own authority.

Nodes run sequentially. Only model requests have an explicit, bounded retry path.
RunStore snapshots remain the single recovery record: resuming starts a fresh
decision turn and never replays a tool node from a graph checkpoint.
"""
import asyncio
import json
from time import perf_counter
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from kong.continuity.contracts import ContextItem, ContextSource
from kong.contracts import Act, Mode, NeedDiscovery, Status, Transition
from kong.models.base import ModelError, ModelProtocolError
from kong.runtime.metrics import measure
from kong.skills.tools import SkillTool
from kong.tools.permissions import PermissionPolicy


class GraphState(TypedDict, total=False):
    context: Any
    decision: Any
    context_only: bool
    transition: Transition | None
    retries: int
    protocol_repairs: int
    route: str


class RuntimeGraph:
    def __init__(self, runtime):
        self.runtime = runtime

    def compile(self):
        graph = StateGraph(GraphState)
        nodes = {"prepare": self.prepare, "model": self.model, "authorize": self.authorize,
                 "execute": self.execute, "transition": self.transition, "checkpoint": self.checkpoint}
        for name, node in nodes.items():
            async def guarded(state, node=node):
                try:
                    return await node(state)
                except asyncio.CancelledError:
                    # Cancelling a child request/tool is a user stop, not a failed
                    # graph node. External driver cancellation still propagates.
                    rt = self.runtime
                    if not rt._cancel_requested:
                        raise
                    rt._apply_inputs()
                    if rt.state.status == Status.RUNNING:
                        rt.controller.human(rt.state, rt.history, "interrupt")
                    rt.save()
                    return {"route": "end", "context": None, "decision": None}
            graph.add_node(name, guarded)
        graph.add_edge(START, "prepare")
        destinations = {"prepare": ("model", "prepare"), "model": ("authorize", "prepare"),
                        "authorize": ("execute", "transition", "checkpoint", "prepare"),
                        "execute": ("transition", "checkpoint", "prepare"),
                        "transition": ("checkpoint", "prepare"), "checkpoint": ("prepare",)}
        for name, targets in destinations.items():
            routes = {target: target for target in targets}
            routes["end"] = END
            graph.add_conditional_edges(name, lambda state: state["route"], routes)
        return graph.compile(name="kong_runtime")

    async def prepare(self, state):
        rt = self.runtime
        # Preserve the run's learned transport recovery across service restarts
        # and model-config refreshes. History is authoritative, not a fake reply.
        if any(event.type == "model_error" and (
            any(item.get("code") == "provider_json_blank" for item in event.payload.get("diagnostics", []))
            or "Model returned empty JSON content" in event.payload.get("error", "")) for event in rt.history.events):
            recover = getattr(rt.model, "recover_json_filter", None)
            recovery = recover() if callable(recover) else None
            if recovery:
                rt.history.append("feedback", rt.state.turn_count, provider_json_filter_bypassed=True,
                    instruction="A previous response was blank. The provider JSON filter is disabled for this run; return one strict JSON Decision. The user-facing SVG/code format applies to the artifact, not the outer envelope.")
                rt.emit("model_retry", recovery)
        rt._apply_inputs()
        if not rt.controller.start_turn(rt.state):
            return {"route": "end", "context": None, "decision": None}
        rt.save()  # Consume the turn before context assembly or a failed HTTP call.
        try:
            context = await self._context()
        except ModelError as exc:
            return await self._model_error(state, exc)
        except Exception as exc:
            return self._unexpected(exc)
        if rt._apply_inputs():
            return {"route": "prepare", "context": None, "decision": None}
        return {"route": "model", "context": context, "decision": None, "transition": None}

    async def _context(self):
        rt = self.runtime
        skill_tool = next((rt.registry.get(n) for n in rt.registry.names()
                           if isinstance(rt.registry.get(n), SkillTool)), None)
        rt.context_engine.supplemental_items = (skill_tool.catalog.context_items(rt.history, rt.state.run_id)
                                                if skill_tool else [])
        if rt.constraints or rt.state.requires_replan or rt.executor.permissions != PermissionPolicy():
            rt.context_engine.supplemental_items.append(ContextItem(category="current_user", priority=0,
                content=json.dumps({"active_constraints": rt.constraints,
                "permission_policy": rt.executor.permissions.model_dump(),
                "input_rule": "Newest goal/constraints override stale decisions; use fresh evidence for a changed goal."},
                ensure_ascii=False), sources=[ContextSource(kind="state", run_id=rt.state.run_id)]))
        from kong.runtime.finalization import completion_guidance
        with measure("validation_seconds"):
            guidance = completion_guidance(rt.controller.completion_gate, rt.state, rt.history)
        if guidance:
            rt.context_engine.supplemental_items.append(ContextItem(category="runtime_feedback", priority=0,
                content="RUNTIME VERIFICATION STATUS:\n" + json.dumps(guidance, ensure_ascii=False, separators=(",", ":")),
                sources=[ContextSource(kind="state", run_id=rt.state.run_id, path="completion_contract")]))
        if not guidance or guidance["additional_tool_required"]:
            from kong.runtime.recovery_feedback import patch_failure_guidance
            with measure("validation_seconds"):
                feedback = patch_failure_guidance(rt.state, rt.history, rt.workspace)
            if feedback:
                rt.context_engine.supplemental_items.append(ContextItem(category="runtime_feedback", priority=0,
                    content="PATCH FAILURE STATUS:\n" + json.dumps(feedback, ensure_ascii=False, separators=(",", ":")),
                    sources=[ContextSource(kind="observation", run_id=rt.state.run_id, action_id=feedback["failed_observation"])]))
        latest = next((e for e in reversed(rt.history.events) if e.type in {"decision", "model_error"}), None)
        if latest and latest.type == "model_error":
            repair = next((e for e in reversed(rt.history.events) if e.turn == latest.turn
                           and "protocol_rejected" in e.payload), None)
            if repair:
                rt.context_engine.supplemental_items.append(ContextItem(category="runtime_feedback", priority=0,
                    content="DECISION REPAIR STATUS:\n" + json.dumps(repair.payload, ensure_ascii=False, separators=(",", ":")),
                    sources=[ContextSource(kind="event", run_id=rt.state.run_id, event_index=rt.history.events.index(repair))]))
        with measure("context_build_seconds"):
            return await rt.context_engine.prepare(thread=rt.thread, state=rt.state,
                                                   history=rt.history, tools=rt.registry.definitions())

    async def model(self, state):
        rt = self.runtime
        if rt._apply_inputs():
            return {"route": "prepare", "context": None}
        try:
            decision = await rt._generate(state["context"])
        except ModelError as exc:
            return await self._model_error(state, exc)
        except Exception as exc:
            return self._unexpected(exc)
        return {"route": "authorize", "decision": decision, "context": None, "protocol_repairs": 0}

    async def _model_error(self, state, exc):
        rt = self.runtime
        rt.history.append("model_error", rt.state.turn_count, error=str(exc),
                          diagnostics=getattr(exc, "diagnostics", []), category=exc.category,
                          retryable=exc.retryable, status_code=exc.status_code,
                          fatal_configuration=exc.fatal_configuration,
                          response=getattr(rt.model, "last_response", {}))
        rt.emit("model_error", {"category": exc.category, "retryable": exc.retryable,
                                "status_code": exc.status_code, "error": str(exc),
                                "diagnostics": getattr(exc, "diagnostics", []),
                                "response": getattr(rt.model, "last_response", {})})
        if rt._apply_inputs():
            return {"route": "prepare", "context": None, "decision": None}
        blank_json = any(item.get("code") == "provider_json_blank" for item in getattr(exc, "diagnostics", []))
        recover = getattr(rt.model, "recover_json_filter", None)
        recovery = recover() if blank_json and callable(recover) else None
        if recovery:
            rt.history.append("feedback", rt.state.turn_count, provider_json_filter_bypassed=True,
                instruction="The provider returned whitespace instead of a decision. Its JSON filter is disabled for this run; host schema validation remains strict. Return exactly one JSON Decision. A user request for SVG/code-only applies to the delivered artifact, never to the outer Decision envelope.")
            rt.emit("model_retry", recovery)
            rt.save()
            return {"route": "prepare", "context": None, "decision": None}
        truncated = any(item.get("code") == "output_truncated" for item in getattr(exc, "diagnostics", []))
        if isinstance(exc, ModelProtocolError) and not truncated and state.get("protocol_repairs", 0) < 1:
            from kong.models.diagnostics import repair_feedback
            instruction = ("No action executed. Correct native function arguments at the listed paths. "
                           "Use tool_calls, not a JSON Decision in content; call kong_respond alone for completion."
                           if getattr(rt.model, "native_tools", False) else
                           "No action executed. Correct the JSON format at the listed paths on the next budgeted turn.")
            rt.history.append("feedback", rt.state.turn_count, protocol_rejected=repair_feedback(exc.diagnostics),
                              instruction=instruction)
            rt.emit("transition", {"turn": rt.state.turn_count, "reason": "protocol_repair", "control": "continue"})
            rt.save()
            return {"route": "prepare", "context": None, "decision": None, "protocol_repairs": 1}
        retries = state.get("retries", 0)
        if (not isinstance(exc, ModelProtocolError) and exc.retryable and retries < rt.model_retry_limit
                and rt.state.turn_count < rt.state.hard_turn_limit):
            retries += 1
            delay = max(0.1, min(5, exc.retry_after or 0.25 * 2 ** (retries - 1)))
            rt.emit("model_retry", {"category": exc.category, "attempt": retries,
                                    "limit": rt.model_retry_limit, "delay_seconds": delay})
            try:
                with measure("retry_wait_seconds"):
                    await asyncio.wait_for(rt._input_signal.wait(), timeout=delay)
            except TimeoutError:
                pass
            return {"route": "prepare", "retries": retries, "context": None, "decision": None}
        rt.state.status = Status.WAITING_USER
        rt.state.pending_question = str(exc) + " 修正服务配置后回复 /answer 重试。"
        rt.save()
        return {"route": "end", "context": None, "decision": None}

    def _unexpected(self, exc):
        rt = self.runtime
        rt.history.append("model_error", rt.state.turn_count, error=type(exc).__name__)
        rt.state.status = Status.FAILED
        rt.state.stop_reason = "unexpected_model_error"
        rt.save()
        return {"route": "end", "context": None, "decision": None}

    def _discard_input(self):
        if self.runtime._apply_inputs():
            self.runtime.emit("decision_discarded", {"reason": "new_user_input"})
            return {"route": "prepare", "decision": None}
        return None

    async def authorize(self, state):
        rt = self.runtime
        discarded = self._discard_input()
        if discarded:
            return discarded
        decision = state["decision"]
        rt.history.append("decision", rt.state.turn_count, decision=decision.model_dump(mode="json"))
        proposal_provider = getattr(rt.model, "take_memory_delta", None)
        if proposal_provider:
            proposal = proposal_provider()
            if proposal is not None:
                rt.history.append("feedback", rt.state.turn_count, memory_delta_proposal=proposal)
        context_only = (isinstance(decision, (Act, NeedDiscovery)) and all(
            action.name in rt.registry.names() and isinstance(rt.registry.get(action.name), SkillTool)
            for action in decision.actions))
        if isinstance(decision, (Act, NeedDiscovery)) and not context_only:
            rt.state.requires_evidence = True
        denial = rt.controller.authorize(rt.state, decision, context_only=context_only)
        transition = rt._limit_recall(decision)
        if transition is None and denial:
            rt.history.append("feedback", rt.state.turn_count, error=denial)
            transition = rt.controller.checkpoint(rt.state)
        if transition is not None:
            return {"route": "checkpoint", "transition": transition}
        return {"route": "execute" if isinstance(decision, (Act, NeedDiscovery)) else "transition",
                "context_only": context_only}

    async def execute(self, state):
        rt = self.runtime
        discarded = self._discard_input()
        if discarded:
            return discarded
        decision = state["decision"]
        if state["context_only"]:
            transition = await self._skills(decision)
        else:
            revoked = await rt._actions(decision)
            if not revoked:
                return {"route": "transition"}
            transition = Transition(control="pause" if rt.state.status == Status.WAITING_USER else
                                    "stop" if rt.state.status == Status.STOPPED else "continue", reason="batch_revoked")
        return {"route": "checkpoint", "transition": transition}

    async def _skills(self, decision):
        rt = self.runtime
        for action in decision.actions:
            if rt._apply_inputs():
                rt.emit("batch_revoked", {"reason": "new_user_input"})
                break
            skill_id = f"context{1 + rt.metrics.tool_calls}"
            started = perf_counter()
            try:
                with measure("tool_wait_seconds"):
                    result = await rt._execute_timed(skill_id, action)
            finally:
                rt.metrics.tool_wall_seconds += perf_counter() - started
            rt.history.append("feedback", rt.state.turn_count, skill_action=action.model_dump(), skill_result=result.model_dump())
            rt.save()
        resources = {(e.payload["skill_result"]["output"].get("id"), e.payload["skill_result"]["output"].get("resource"))
                     for e in rt.history.events if e.payload.get("skill_result", {}).get("success")
                     and isinstance(e.payload["skill_result"].get("output"), dict)
                     and e.payload["skill_result"]["output"].get("resource")}
        if (rt.state.mode == Mode.AUTO and not rt.history.observations
                and rt.state.turn_count == rt.state.turn_budget == 4 and len(resources) >= 2):
            rt.state.turn_budget = min(6, rt.state.hard_turn_limit)
            rt.history.append("feedback", rt.state.turn_count,
                              instruction="Two startup turns granted after distinct skill/reference preparation; no environment progress credited.",
                              skill_preparation_allowance=2)
        return (Transition(control="continue", reason="skill_context_loaded")
                if rt.state.pending_approval else rt.controller.checkpoint(rt.state))

    async def transition(self, state):
        discarded = self._discard_input()
        if discarded:
            return discarded
        rt = self.runtime
        transition = rt.controller.transition(rt.state, state["decision"], rt.history)
        return {"route": "checkpoint", "transition": transition}

    async def checkpoint(self, state):
        rt = self.runtime
        transition = state["transition"]
        rt._record_verification_checkpoint()
        rt.history.append("feedback", rt.state.turn_count, transition=transition.model_dump())
        rt.emit("transition", {"turn": rt.state.turn_count, **transition.model_dump()})
        rt.save()
        await rt.context_engine.commit(state=rt.state, history=rt.history)
        return {"route": "prepare" if rt.state.status == Status.RUNNING else "end", "decision": None}
