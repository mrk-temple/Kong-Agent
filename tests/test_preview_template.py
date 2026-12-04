import asyncio
import json
import pytest
from kong.application.contracts import AppError, RunCreate, ThreadCreate
from kong.application.service import ApplicationService
from kong.contracts import Act, Action, FinalResponse, NeedUserInput
from kong.models.fake import ScriptedModel


@pytest.mark.parametrize("fault", [None, "wrong_count", "extra_key", "missing_readback", "missing_source_read", "source_changed"])
def test_csv_template_completes_without_user_answer_and_rejects_false_success(tmp_path, fault):
    async def check():
        value = {"row_count": 99 if fault == "wrong_count" else 2}
        if fault == "extra_key":
            value["unsupported"] = True
        decisions = []
        if fault != "missing_source_read":
            decisions.append(Act(actions=[Action(name="read_file", arguments={"path": "input.csv"})]))
        decisions.append(Act(actions=[Action(name="write_file", arguments={"path": "summary.json", "content": json.dumps(value)})]))
        if fault != "missing_readback":
            decisions.append(Act(actions=[Action(name="read_file", arguments={"path": "summary.json"})]))
        final_id = "a" + str(len(decisions))
        decisions += [FinalResponse(content="summary ready", evidence_ids=[final_id]), NeedUserInput(question="请审阅异常")]
        class Driver(ScriptedModel):
            async def generate(self, context):
                if fault == "source_changed" and self.calls == 1:
                    (tmp_path / "workspace" / "input.csv").write_text("name\nchanged\n", encoding="utf-8")
                return await super().generate(context)
        model = Driver(decisions)
        async with ApplicationService(tmp_path, model_factory=lambda: model) as app:
            (app.factory.workspace.root / "input.csv").write_text("name\nalice\nbob\n", encoding="utf-8")
            thread = await app.create_thread(ThreadCreate(command_id="thread"))
            body = RunCreate(command_id="run", text="汇总 CSV 行数", intent="task", task_template={"source": "input.csv"})
            receipt = await app.create_run(thread["thread_id"], body)
            await app.wait(receipt["run_id"])
            detail = await app.run_detail(receipt["run_id"])
            if fault:
                assert detail["outcome_kind"] != "task_accepted"
                assert detail["status"] == "waiting_user"
            else:
                assert detail["outcome_kind"] == "task_accepted"
                assert all(c["verified"] for c in detail["report"]["criteria"])
                assert await app.create_run(thread["thread_id"], body) == receipt
                (app.factory.workspace.root / "input.csv").unlink()
                assert await app.create_run(thread["thread_id"], body) == receipt
                assert model.calls == 4
        if fault is None:
            async with ApplicationService(tmp_path, model_factory=lambda: ScriptedModel([])) as app:
                assert await app.create_run(thread["thread_id"], body) == receipt
                assert app.tasks == {}
    asyncio.run(check())


@pytest.mark.parametrize("source,target", [("missing.csv", "summary.json"), ("input.csv", "input.csv"), ("../core.db", "out.json"), ("input.csv", "../out.json")])
def test_template_invalid_inputs_do_not_call_model(tmp_path, source, target):
    async def check():
        model = ScriptedModel([])
        async with ApplicationService(tmp_path, model_factory=lambda: model) as app:
            thread = await app.create_thread(ThreadCreate(command_id="thread"))
            (app.factory.workspace.root / "input.csv").write_text("name\nx\n", encoding="utf-8")
            with pytest.raises(AppError) as error:
                await app.create_run(thread["thread_id"], RunCreate(command_id="run", text="count", intent="task",
                    task_template={"source": source, "target": target}))
            assert error.value.code == "template_input"
            assert model.calls == 0
            assert not app.factory.store.list_runs()
    asyncio.run(check())
