"""Offline regressions for the audited Local Preview gaps; synthetic Core only."""
import asyncio

from kong.application.contracts import HumanCommand, RunCreate, ThreadCreate
from kong.application.service import ApplicationService
from kong.contracts import (
    Act, Action, CompletePlanStep, Criterion, FinalResponse, Plan, PlanProposal, PlanStep,
)
from kong.models.fake import ScriptedModel
from kong.completion_contracts import StepRequirements
from kong.application.contracts import AppError, CandidateCommand
import pytest


def test_unstructured_plan_is_not_verified_task_acceptance(tmp_path):
    async def check():
        criterion = Criterion(id="result", description="exact", kind="file_equals",
                              path="result.txt", expected_text="OK\n")
        model = ScriptedModel([
            PlanProposal(plan=Plan(goal="write/read", rationale="review", steps=[
                PlanStep(id="write", title="write result.txt"),
                PlanStep(id="read", title="read_file result.txt")], success_criteria=[criterion])),
            Act(actions=[Action(name="write_file", arguments={"path": "result.txt", "content": "OK\n"})]),
            CompletePlanStep(step_id="write", evidence_ids=["a1"]),
            CompletePlanStep(step_id="read", evidence_ids=["a1"]),
            FinalResponse(content="Read back verified.", evidence_ids=["a1"]),
        ])
        async with ApplicationService(tmp_path, model_factory=lambda: model) as app:
            thread = await app.create_thread(ThreadCreate(command_id="thread"))
            receipt = await app.create_run(thread["thread_id"], RunCreate(
                command_id="run", text="write/read", intent="task", mode="plan", acceptance=[criterion]))
            await app.wait(receipt["run_id"])
            await app.human(receipt["run_id"], HumanCommand(command_id="approve", kind="approve", revision=1))
            await app.wait(receipt["run_id"])
            detail = await app.run_detail(receipt["run_id"])
            assert detail["outcome_kind"] == "task_review_required"
            assert all(s["verification"] == "reported" for s in detail["plan"]["steps"])
            assert detail["outcome_kind"] == "task_review_required"
    asyncio.run(check())


def test_strict_read_step_rejects_write_receipt_then_accepts_readback(tmp_path):
    async def check():
        criterion = Criterion(id="result", description="exact", kind="file_equals", path="result.txt", expected_text="OK\n")
        write = PlanStep(id="write", title="arbitrary title", requirements=StepRequirements(
            tool_name="write_file", arguments_match={"path": "result.txt", "content": "OK\n"}, evidence_scope="event"))
        read = PlanStep(id="read", title="no keywords", requirements=StepRequirements(
            tool_name="read_file", arguments_match={"path": "result.txt"}, artifact_paths=["result.txt"],
            required_reads=["result.txt"], require_readback=True))
        model = ScriptedModel([
            PlanProposal(plan=Plan(goal="write/read", rationale="review", steps=[write, read], success_criteria=[criterion])),
            Act(actions=[Action(name="write_file", arguments={"path": "result.txt", "content": "OK\n"})]),
            CompletePlanStep(step_id="write", evidence_ids=["a1"]),
            CompletePlanStep(step_id="read", evidence_ids=["a1"]),
            Act(actions=[Action(name="read_file", arguments={"path": "result.txt"})]),
            CompletePlanStep(step_id="read", evidence_ids=["a2"]),
            FinalResponse(content="read back", evidence_ids=["a2"]),
        ])
        async with ApplicationService(tmp_path, model_factory=lambda: model) as app:
            thread = await app.create_thread(ThreadCreate(command_id="thread"))
            receipt = await app.create_run(thread["thread_id"], RunCreate(command_id="run", text="write/read", intent="task", mode="plan", acceptance=[criterion]))
            await app.wait(receipt["run_id"])
            await app.human(receipt["run_id"], HumanCommand(command_id="approve", kind="approve", revision=1))
            await app.wait(receipt["run_id"])
            detail = await app.run_detail(receipt["run_id"])
            assert detail["outcome_kind"] == "task_accepted"
            assert detail["plan"]["steps"][1]["evidence_ids"] == ["a2"]
            assert all(s["verification"] == "verified" for s in detail["plan"]["steps"])
            runtime = app.runtimes[receipt["run_id"]]
            assert any(e.payload.get("step_rejected") for e in runtime.history.events)
            from kong.runtime.gates import CompletionGate
            gate = CompletionGate(runtime.workspace)
            final = FinalResponse(content="stale", evidence_ids=["a2"])
            (runtime.workspace.root / "result.txt").write_text("changed", encoding="utf-8")
            assert any("Plan step read" in p for p in gate.check(runtime.state, final, runtime.history))
    asyncio.run(check())


@pytest.mark.parametrize("change", ["wrong_tool", "wrong_target", "wrong_operation", "unknown", "legacy", "partial", "new_failure"])
def test_step_evidence_rejects_mismatches(tmp_path, change):
    from kong.contracts import History, Observation, RunState
    from kong.runtime.evidence import fingerprint
    from kong.runtime.plan_steps import step_problems
    from kong.workspace import Workspace
    workspace = Workspace(tmp_path)
    (tmp_path / "x.txt").write_text("OK", encoding="utf-8")
    versions = {"x.txt": fingerprint(workspace, "x.txt")}
    obs = Observation(action_id="a1", turn=1, action=Action(name="read_file", arguments={"path": "x.txt"}),
        success=True, output="OK", fingerprint="f", output_hash="h", effect="read", evidence_version=2,
        artifact_versions=versions, artifact_versions_before=versions)
    step = PlanStep(id="read", title="arbitrary", requirements=StepRequirements(tool_name="read_file",
        arguments_match={"path": "x.txt"}, artifact_paths=["x.txt"], required_reads=["x.txt"], require_readback=True))
    history = History(observations=[obs])
    state = RunState(goal="test")
    assert not step_problems(step, ["a1"], state, history, workspace)
    if change == "wrong_tool":
        obs.action.name = "write_file"
    elif change == "wrong_target":
        obs.action.arguments = {"path": "other.txt"}
    elif change == "wrong_operation":
        obs.action.arguments = {"path": "x.txt", "operation": "different"}
    elif change == "unknown":
        obs.outcome_unknown = True
    elif change == "legacy":
        obs.evidence_version = 1
    elif change == "partial":
        obs.output = {"offset": 0, "truncated": True, "content": "OK"}
    else:
        history.observations.append(obs.model_copy(update={"action_id": "a2", "success": False}))
    assert step_problems(step, ["a1"], state, history, workspace)


def test_memory_request_confirmation_restart_and_duplicate(tmp_path):
    async def check():
        model = ScriptedModel([FinalResponse(content="已永久保存")])
        async with ApplicationService(tmp_path, model_factory=lambda: model) as app:
            thread = await app.create_thread(ThreadCreate(command_id="thread"))
            body = RunCreate(command_id="run", text="记住简短中文", intent="chat", mode="fast",
                             memory_save={"content": "简短中文", "category": "preference"})
            run = await app.create_run(thread["thread_id"], body)
            assert await app.create_run(thread["thread_id"], body) == run
            await app.wait(run["run_id"])
            request = (await app.run_detail(run["run_id"]))["memory_save"]
            assert request["status"] == "awaiting_confirmation"
            assert not (await app.memory_records())["items"]
            with pytest.raises(AppError):
                await app.memory_save_confirm(run["run_id"], CandidateCommand(command_id="bad", approved_digest="0" * 64))
        async with ApplicationService(tmp_path, model_factory=lambda: ScriptedModel([])) as app:
            request = (await app.run_detail(run["run_id"]))["memory_save"]
            command = CandidateCommand(command_id="confirm", approved_digest=request["digest"])
            receipt = await app.memory_save_confirm(run["run_id"], command)
            assert receipt["status"] == "committed"
            assert await app.memory_save_confirm(run["run_id"], command.model_copy(update={"command_id": "duplicate"})) == receipt
            assert len((await app.memory_records())["items"]) == 1
            assert (await app.run_detail(run["run_id"]))["fresh_required"]
        async with ApplicationService(tmp_path, model_factory=lambda: ScriptedModel([])) as app:
            assert (await app.run_detail(run["run_id"]))["memory_save"]["status"] == "committed"
    asyncio.run(check())


def test_chat_save_claim_has_authoritative_unsaved_status(tmp_path):
    async def check():
        model = ScriptedModel([FinalResponse(content="已为你永久保存")])
        async with ApplicationService(tmp_path, model_factory=lambda: model) as app:
            thread = await app.create_thread(ThreadCreate(command_id="thread"))
            receipt = await app.create_run(thread["thread_id"], RunCreate(
                command_id="run", text="请记住中文回答", intent="chat", mode="fast"))
            await app.wait(receipt["run_id"])
            detail = await app.run_detail(receipt["run_id"])
            assert detail["memory_save"]["status"] == "not_requested"
            assert detail["messages"][-1]["content"] == "已为你永久保存"
            assert not (await app.memory_records())["items"]
    asyncio.run(check())


@pytest.mark.parametrize("scenario", ["partial", "failed", "unknown"])
def test_memory_request_failure_and_recovery_boundaries(tmp_path, scenario):
    async def check():
        async with ApplicationService(tmp_path, model_factory=lambda: ScriptedModel([FinalResponse(content="saved")])) as app:
            thread = await app.create_thread(ThreadCreate(command_id="thread"))
            run = await app.create_run(thread["thread_id"], RunCreate(command_id="run", text="save", intent="chat", mode="fast",
                memory_save={"content": "synthetic preference", "bottle_id": "missing" if scenario == "failed" else "personal-memory"}))
            await app.wait(run["run_id"])
            request = app.memory_save_status(run["run_id"])
            confirm = CandidateCommand(command_id="confirm", approved_digest=request["digest"])
            calls = []
            if scenario == "unknown":
                def claim():
                    from kong.application.service import payload_hash
                    app.events.claim(request["command_id"], payload_hash({"route": "save_request", "run_id": run["run_id"], "digest": request["digest"]}))
                claim()
                async def forbidden(*args):
                    calls.append(args)
                    raise AssertionError("unknown result was replayed")
                app.admin.remember = forbidden
                with pytest.raises(AppError) as error:
                    await app.memory_save_confirm(run["run_id"], confirm)
                assert error.value.code == "action_unknown"
                assert app.memory_save_status(run["run_id"])["status"] == "unknown"
                assert not calls
            elif scenario == "failed":
                failed = await app.memory_save_confirm(run["run_id"], confirm)
                assert failed["status"] == "failed"
                assert await app.memory_save_confirm(run["run_id"], confirm) == failed
                assert not (await app.memory_records())["items"]
            else:
                from kong.memory.errors import MemoryError
                def inject_partial():
                    method = app.admin.core.add_memory_to_bottle
                    def fail(*args, **kwargs):
                        raise MemoryError("synthetic membership failure")
                    app.admin.core.add_memory_to_bottle = fail
                    return method
                method = await app.admin.invoke(inject_partial)
                partial = await app.memory_save_confirm(run["run_id"], confirm)
                assert partial["status"] == "partial"
                assert partial["record_id"]
                def repair():
                    app.admin.core.add_memory_to_bottle = method
                await app.admin.invoke(repair)
                committed = await app.memory_save_confirm(run["run_id"], confirm)
                assert committed["status"] == "committed"
                assert committed["record_id"] == partial["record_id"]
                assert len((await app.memory_records())["items"]) == 1
    asyncio.run(check())


def test_save_commit_with_lost_application_receipt_is_unknown_and_never_replayed(tmp_path):
    async def check():
        async with ApplicationService(tmp_path, model_factory=lambda: ScriptedModel([FinalResponse(content="done")])) as app:
            thread = await app.create_thread(ThreadCreate(command_id="thread"))
            receipt = await app.create_run(thread["thread_id"], RunCreate(command_id="run", text="save", intent="chat",
                mode="fast", memory_save={"content": "synthetic"}))
            await app.wait(receipt["run_id"])
            request = app.memory_save_status(receipt["run_id"])
            async def lose_receipt():
                raise RuntimeError("synthetic crash after Core commit")
            app.sync_memory_events = lose_receipt
            with pytest.raises(RuntimeError):
                await app.memory_save_confirm(receipt["run_id"], CandidateCommand(command_id="confirm", approved_digest=request["digest"]))
            assert len((await app.memory_records())["items"]) == 1
        async with ApplicationService(tmp_path, model_factory=lambda: ScriptedModel([])) as app:
            assert app.memory_save_status(receipt["run_id"])["status"] == "unknown"
            with pytest.raises(AppError) as error:
                await app.memory_save_confirm(receipt["run_id"], CandidateCommand(command_id="another", approved_digest=request["digest"]))
            assert error.value.code == "action_unknown"
            assert len((await app.memory_records())["items"]) == 1
    asyncio.run(check())


def test_legacy_snapshot_and_command_digest_are_not_upgraded(tmp_path):
    from kong.application.service import payload_hash, run_payload
    old = PlanStep.model_validate({"id": "old", "title": "done", "done": True, "evidence_ids": ["a1"]})
    assert old.verification == "legacy" and old.requirements is None
    body = RunCreate(command_id="old", text="hello", intent="chat")
    old_payload = body.model_dump(mode="json")
    old_payload.pop("memory_save")
    old_payload.pop("task_template")
    assert payload_hash(run_payload(body, route="run", thread_id="t")) == payload_hash({"route": "run", "thread_id": "t", **old_payload})


def test_step_rejects_reused_and_preapproval_evidence(tmp_path):
    from kong.contracts import Event, History, Observation, RunState
    from kong.runtime.plan_steps import step_problems
    from kong.workspace import Workspace
    requirements = StepRequirements(tool_name="write_file", evidence_scope="event", arguments_match={"path": "x.txt"})
    earlier = PlanStep(id="one", title="one", requirements=requirements, done=True, verification="verified", evidence_ids=["a1"])
    current = PlanStep(id="two", title="two", requirements=requirements)
    plan = Plan(goal="test", rationale="test", steps=[earlier, current], revision=2, approved_revision=2,
        success_criteria=[Criterion(id="x", description="x")])
    state = RunState(goal="test", plan=plan)
    observation = Observation(action_id="a1", turn=3, action=Action(name="write_file", arguments={"path": "x.txt"}),
        success=True, evidence_version=2, fingerprint="f", output_hash="h")
    history = History(events=[Event(type="human", turn=2, payload={"command": "approve", "revision": 2})], observations=[observation])
    assert step_problems(current, ["a1"], state, history, Workspace(tmp_path))
    earlier.evidence_ids = []
    observation.turn = 1
    assert step_problems(current, ["a1"], state, history, Workspace(tmp_path))
