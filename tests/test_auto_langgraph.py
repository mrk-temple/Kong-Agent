"""Unstructured AUTO tasks execute and verify through the real graph and tools."""
import asyncio

import pytest

from kong.application.contracts import RunCreate, ThreadCreate
from kong.application.service import ApplicationService
from kong.contracts import Act, Action, FinalResponse, NeedUserInput, ProgressAssessment, Status
from kong.models.fake import ScriptedModel
from kong.reporting import run_report
from kong.runtime.gates import CompletionGate
from kong.runtime.loop import Runtime
from kong.storage import RunStore
from kong.tools.defaults import default_registry
from kong.workspace import Workspace


def action(name, **arguments):
    return Act(actions=[Action(name=name, arguments=arguments)])


def make(path, decisions=()):
    workspace = Workspace(path)
    return Runtime.new("Create a useful note", ScriptedModel(list(decisions)), workspace,
                       default_registry(workspace), store=RunStore(path / ".kong/runs"))


def test_auto_api_runs_without_answer_sheet_and_requires_final_readback(tmp_path):
    async def scenario():
        model = ScriptedModel([
            action("write_file", path="notes.txt", content="A note based on the user's goal\n"),
            FinalResponse(content="done", evidence_ids=["a1"]),
            action("read_file", path="notes.txt"),
            FinalResponse(content="Created and inspected notes.txt", evidence_ids=["a2"]),
        ])
        async with ApplicationService(tmp_path, model_factory=lambda: model) as app:
            thread = await app.create_thread(ThreadCreate(command_id="thread"))
            body = RunCreate(command_id="run", text="Write a useful note", intent="task", mode="auto")
            receipt = await app.create_run(thread["thread_id"], body)
            assert await app.create_run(thread["thread_id"], body) == receipt
            await app.wait(receipt["run_id"])
            detail = await app.run_detail(receipt["run_id"])
            assert detail["status"] == "completed" and detail["outcome_kind"] == "task_completed"
            assert model.calls == 4
            runtime = app.runtimes[receipt["run_id"]]
            assert runtime.state.completion_scope == "autonomous"
            assert any(e.payload.get("completion_rejected") for e in runtime.history.events)
            assert not any("acceptance_criteria_required" == e.data.get("reason") for e in runtime.run_events)
            assert {"prepare", "model", "authorize", "execute", "transition", "checkpoint"} <= set(runtime.graph.get_graph().nodes)
            report = detail["report"]
            assert report["orchestrator"] == "langgraph"
            assert report["verification"]["autonomous_checks_passed"] is True
            assert report["verification"]["business_accepted"] is False
            assert report["criteria"][0]["evidence_ids"] == ["a2"]
    asyncio.run(scenario())


def test_auto_task_cannot_finish_with_an_unsupported_prose_claim(tmp_path):
    async def scenario():
        model = ScriptedModel([FinalResponse(content="All files delivered"), NeedUserInput(question="Which missing source should I use?")])
        async with ApplicationService(tmp_path, model_factory=lambda: model) as app:
            thread = await app.create_thread(ThreadCreate(command_id="thread"))
            receipt = await app.create_run(thread["thread_id"], RunCreate(command_id="run", text="Create the requested report", intent="task"))
            await app.wait(receipt["run_id"])
            runtime = app.runtimes[receipt["run_id"]]
            assert runtime.state.status == Status.WAITING_USER and runtime.state.final_output is None
            assert runtime.state.stop_reason != "acceptance_criteria_required"
            assert not runtime.history.observations
    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["external_edit", "later_write", "partial_read", "write_id", "invalid_json"])
def test_auto_rejects_stale_partial_or_invalid_final_evidence(tmp_path, change):
    runtime = make(tmp_path)
    content = '{"note":"ready"}'
    if change == "invalid_json":
        content = '{"note":"ready","note":"ambiguous"}'
    asyncio.run(runtime._actions(action("write_file", path="note.json", content=content)))
    read_args = {"path": "note.json", **({"max_chars": 2} if change == "partial_read" else {})}
    asyncio.run(runtime._actions(action("read_file", **read_args)))
    if change == "external_edit":
        (tmp_path / "note.json").write_text('{"note":"changed"}', encoding="utf-8")
    if change == "later_write":
        asyncio.run(runtime._actions(action("write_file", path="other.txt", content="later mutation")))
    evidence = ["a1"] if change == "write_id" else ["a2"]
    gate = CompletionGate(runtime.workspace)
    problems = gate.check(runtime.state, FinalResponse(content="done", evidence_ids=evidence), runtime.history)
    assert any(problem.startswith("AUTO") for problem in problems)
    feedback = gate.rejection_feedback(runtime.state, FinalResponse(content="done", evidence_ids=evidence), runtime.history, problems)
    assert "authority:acceptance_conditions" not in feedback["unsatisfied"]
    if change != "write_id":
        assert feedback["additional_tool_required"]
        assert any(step["kind"] == "verify_artifact" for step in feedback["remaining_steps"])


def test_restore_continues_with_inspection_without_replaying_completed_write(tmp_path):
    runtime = make(tmp_path, [action("write_file", path="note.txt", content="preserve this"), NeedUserInput(question="Continue inspection?")])
    assert asyncio.run(runtime.run()).status == Status.WAITING_USER
    restored = Runtime.restore(runtime.store.load(runtime.state.run_id), ScriptedModel([
        action("read_file", path="note.txt"), FinalResponse(content="Inspected", evidence_ids=["a2"]),
    ]), runtime.workspace, runtime.registry, store=runtime.store)
    restored.human("answer", text="continue")
    assert asyncio.run(restored.run()).status == Status.COMPLETED
    assert [o.action.name for o in restored.history.observations] == ["write_file", "read_file"]
    assert run_report(restored)["verification"]["autonomous_checks_passed"]


def test_old_snapshots_keep_declared_scope(tmp_path):
    runtime = make(tmp_path)
    payload = runtime.snapshot().model_dump(mode="json")
    payload["state"].pop("completion_scope")
    from kong.storage import Snapshot
    restored = Runtime.restore(Snapshot.model_validate(payload), ScriptedModel([]), runtime.workspace, runtime.registry)
    assert restored.state.completion_scope == "declared"


def test_auto_discovers_multiple_sources_without_predeclared_progress_paths(tmp_path):
    decisions = []
    for index in range(10):
        (tmp_path / f"source-{index}.txt").write_text(str(index), encoding="utf-8")
        decisions.append(action("read_file", path=f"source-{index}.txt"))
        if (index + 1) % 4 == 0:
            decisions.append(ProgressAssessment(diagnosis="Read distinct authorized sources", next_strategy="continue"))
    decisions.append(FinalResponse(content="Inspected ten sources", evidence_ids=["a10"]))
    runtime = make(tmp_path, decisions)
    assert asyncio.run(runtime.run()).status == Status.COMPLETED
    assert len(runtime.state.progress_state.read_credit_keys) == 10
    before = runtime.state.progress_state.progress_count
    asyncio.run(runtime._actions(action("read_file", path="source-0.txt")))
    assert runtime.state.progress_state.progress_count == before


def test_auto_constraint_requires_current_readback_without_forgetting_artifact(tmp_path):
    runtime = make(tmp_path)
    asyncio.run(runtime._actions(action("write_file", path="note.txt", content="current")))
    asyncio.run(runtime._actions(action("read_file", path="note.txt")))
    runtime.submit_input("constraint", "Check the result again")
    runtime._apply_inputs()
    gate = CompletionGate(runtime.workspace)
    decision = FinalResponse(content="done", evidence_ids=["a2"])
    assert any(p.startswith("AUTO verification") for p in gate.check(runtime.state, decision, runtime.history))
    asyncio.run(runtime._actions(action("read_file", path="note.txt")))
    assert not gate.check(runtime.state, FinalResponse(content="checked", evidence_ids=["a3"]), runtime.history)


def test_auto_plan_does_not_reintroduce_a_required_answer_sheet(tmp_path):
    from kong.completion_contracts import StepRequirements
    from kong.contracts import CompletePlanStep, Criterion, Plan, PlanProposal, PlanStep
    plan = Plan(goal="Write and inspect a note", rationale="Review this scoped plan", steps=[
        PlanStep(id="inspect", title="Inspect the output", requirements=StepRequirements(
            tool_name="read_file", arguments_match={"path": "note.txt"}, artifact_paths=["note.txt"],
            required_reads=["note.txt"], require_readback=True))], success_criteria=[
        Criterion(id="output", description="Note produced", kind="file_exists", path="note.txt")])
    runtime = make(tmp_path, [PlanProposal(plan=plan), action("write_file", path="note.txt", content="A useful note"),
        action("read_file", path="note.txt"), CompletePlanStep(step_id="inspect", evidence_ids=["a2"]),
        FinalResponse(content="Written and inspected", evidence_ids=["a2"])])
    assert asyncio.run(runtime.run()).status == Status.WAITING_USER
    runtime.human("approve", revision=1)
    assert asyncio.run(runtime.run()).status == Status.COMPLETED
    assert runtime.state.stop_reason == "goal_completed"
    assert not any(e.payload.get("completion_rejected") for e in runtime.history.events)
