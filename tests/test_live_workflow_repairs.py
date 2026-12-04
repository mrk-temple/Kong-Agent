"""Regressions found by the real DeepSeek pelican run; no paid calls here."""
import asyncio
import json

import httpx
import pytest
from pydantic import SecretStr

from kong.application.contracts import HumanCommand, ModelSetup, RunCreate, ThreadCreate
from kong.application.service import ApplicationService
from kong.config import ModelConfig
from kong.models.compatible import CompatibleModel


def test_truncated_run_pauses_once_then_retries_with_updated_configuration(tmp_path, monkeypatch):
    requests = []
    svg = '<svg xmlns="http://www.w3.org/2000/svg"><circle r="10"/></svg>'

    def handler(request):
        body = json.loads(request.content)
        requests.append((body, request.headers["authorization"]))
        if body["max_tokens"] == 128:
            return httpx.Response(200, json={"choices": [{"message": {"content": "partial"}, "finish_reason": "length"}]})
        return httpx.Response(200, json={"choices": [{"message": {
            "content": json.dumps({"kind": "respond", "content": svg})}, "finish_reason": "stop"}]})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            monkeypatch.setattr("kong.application.service.CompatibleModel", lambda config: CompatibleModel(config, client))
            config = ModelConfig(decision_transport="json", base_url="https://api.deepseek.com", model="deepseek-flash",
                                 api_key=SecretStr("old-key-canary"), max_tokens=128)
            async with ApplicationService(tmp_path, model_config=config) as app:
                thread = await app.create_thread(ThreadCreate(command_id="thread"))
                receipt = await app.create_run(thread["thread_id"], RunCreate(command_id="start", text="SVG", intent="chat"))
                await app.wait(receipt["run_id"])
                paused = await app.run_detail(receipt["run_id"])
                assert paused["status"] == "waiting_user" and len(requests) == 1
                assert paused["model_error"]["diagnostics"] == [{"path": "$", "code": "output_truncated"}]
                assert any(e["kind"] == "model_error" and e["data"]["error"] for e in paused["run_events"])
                await app.configure_model(ModelSetup(command_id="settings", base_url=config.base_url, model=config.model,
                    api_key=SecretStr("new-key-canary"), max_tokens=32768, context_window_tokens=262144,
                    thinking_mode="disabled", stream=False))
                await app.human(receipt["run_id"], HumanCommand(command_id="retry", kind="answer", text="按当前模型设置继续原任务"))
                await app.wait(receipt["run_id"])
                completed = await app.run_detail(receipt["run_id"])
                assert completed["status"] == "completed"
                assert completed["messages"][-1]["content"] == svg
                assert completed["memory_save"]["status"] == "not_requested"
                assert requests[1][0]["max_tokens"] == 32768
                assert requests[1][0]["thinking"] == {"type": "disabled"}
                assert requests[1][1] == "Bearer new-key-canary"
                assert "key-canary" not in json.dumps(completed)
                assert "key-canary" not in (tmp_path / "model-config.json").read_text()
    asyncio.run(scenario())


@pytest.mark.parametrize("scenario", ["verified", "declared", "unread", "stale", "invalid_svg"])
def test_verbatim_artifact_delivery_requires_current_readback(tmp_path, scenario):
    from kong.contracts import Act, Action, FinalResponse, NeedUserInput
    from kong.models.fake import ScriptedModel
    svg = '<svg xmlns="http://www.w3.org/2000/svg"><circle r="10"/></svg>\n'
    if scenario == "invalid_svg":
        svg = '<svg xmlns="http://www.w3.org/2000/svg"><broken>'

    async def check():
        decisions = [Act(actions=[Action(name="write_file", arguments={"path": "drawing.svg", "content": svg})])]
        if scenario != "unread":
            decisions.append(Act(actions=[Action(name="read_file", arguments={"path": "drawing.svg"})]))
        if scenario == "stale":
            decisions.append(Act(actions=[Action(name="write_file", arguments={"path": "drawing.svg", "content": svg + " "})]))
        decisions += [FinalResponse(content="This prose must not replace the artifact", artifact_path="drawing.svg",
                                    evidence_ids=["a1" if scenario == "unread" else "a2"]),
                      NeedUserInput(question="Inspection needed")]
        model = ScriptedModel(decisions)
        async with ApplicationService(tmp_path, model_factory=lambda: model) as app:
            thread = await app.create_thread(ThreadCreate(command_id="thread"))
            acceptance = [{"id": "exact", "kind": "file_equals", "path": "drawing.svg", "expected_text": svg,
                           "description": "exact verified file"}] if scenario == "declared" else []
            receipt = await app.create_run(thread["thread_id"], RunCreate(command_id="start", text="deliver SVG", intent="task", acceptance=acceptance))
            await app.wait(receipt["run_id"])
            detail = await app.run_detail(receipt["run_id"])
            if scenario in {"verified", "declared"}:
                assert detail["status"] == "completed"
                assert detail["messages"][-1]["content"] == svg
            else:
                assert detail["status"] != "completed"
                assert app.runtimes[receipt["run_id"]].state.final_output is None
    asyncio.run(check())


def test_run_detail_keeps_tool_arguments_results_and_sanitized_event_fields(tmp_path):
    from kong.contracts import Act, Action, FinalResponse
    from kong.models.fake import ScriptedModel

    async def scenario():
        model = ScriptedModel([
            Act(actions=[Action(name="write_file", arguments={"path": "result.txt", "content": "verified"})]),
            Act(actions=[Action(name="read_file", arguments={"path": "result.txt"})]),
            FinalResponse(content="verified", evidence_ids=["a2"]),
        ])
        async with ApplicationService(tmp_path, model_factory=lambda: model) as app:
            thread = await app.create_thread(ThreadCreate(command_id="thread"))
            receipt = await app.create_run(thread["thread_id"], RunCreate(command_id="start", text="write/read", intent="task"))
            await app.wait(receipt["run_id"])
            detail = await app.run_detail(receipt["run_id"])
            assert detail["status"] == "completed"
            assert detail["observations"][1]["arguments"]["path"] == "result.txt"
            assert detail["observations"][1]["output"] == "verified"
            event = next(e for e in detail["run_events"] if e["kind"] == "action_finished")
            assert event["data"]["id"] == "a1" and event["data"]["success"] is True
            durable = next(e for e in app.events.recent() if e["kind"] == "runtime.action_finished")
            assert durable["data"]["runtime_event"]["data"]["success"] is True
    asyncio.run(scenario())
