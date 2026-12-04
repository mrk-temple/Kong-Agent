"""Whitespace responses must neither authorize actions nor cause endless retries."""
import asyncio
import json

import httpx
import pytest

from kong.config import ModelConfig
from kong.contracts import Status
from kong.models.compatible import CompatibleModel
from kong.runtime.loop import Runtime
from kong.tools.defaults import default_registry
from kong.workspace import Workspace


def sse(content, reasoning=""):
    chunks = [
        {"choices": [{"index": 0, "delta": {"reasoning_content": reasoning}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"content": content}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}},
    ]
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                         text="".join("data: " + json.dumps(item) + "\n\n" for item in chunks) + "data: [DONE]\n\n")


def test_blank_deepseek_filter_is_bypassed_on_a_budgeted_turn_with_strict_tools(tmp_path):
    svg = '<svg xmlns="http://www.w3.org/2000/svg"><circle r="8"/></svg>'
    decisions = [
        {"kind": "act", "actions": [{"name": "write_file", "arguments": {"path": "bird.svg", "content": svg}}]},
        {"kind": "act", "actions": [{"name": "read_file", "arguments": {"path": "bird.svg"}}]},
        {"kind": "respond", "content": "file ready", "artifact_path": "bird.svg", "evidence_ids": ["a2"]},
    ]
    requests, receipts = [], []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        assert body["max_tokens"] == 65536 and body["thinking"] == {"type": "enabled"}
        assert body["reasoning_effort"] == "low" and body["stream"] is True
        if len(requests) == 1:
            assert "response_format" in body
            return sse(" " * 9000, "PRIVATE_REASONING_CANARY")
        assert "response_format" not in body
        return sse(json.dumps(decisions[len(requests) - 2]))

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model = CompatibleModel(ModelConfig(decision_transport="json", base_url="https://api.deepseek.com", model="deepseek-flash",
                stream=True, thinking_mode="enabled", reasoning_effort="low", max_tokens=65536,
                context_window_tokens=1048576), client)
            model.on_request = lambda stage, data: receipts.append((stage, data))
            workspace = Workspace(tmp_path)
            runtime = Runtime.new("draw SVG", model, workspace, default_registry(workspace), completion_scope="autonomous")
            runtime.state.requires_evidence = True
            assert (await runtime.run()).status == Status.COMPLETED
            assert runtime.state.final_output == svg
            assert runtime.metrics.model_calls == len(requests) == 4
            assert model.config.json_mode is True  # Run recovery does not secretly rewrite user preferences.
            assert len([e for e in runtime.run_events if e.kind == "model_retry"]) == 1
            error = next(e for e in runtime.history.events if e.type == "model_error")
            assert error.payload["response"]["content_chars"] == 9000
            assert error.payload["response"]["non_whitespace_chars"] == 0
            assert error.payload["response"]["reasoning_chars"] == len("PRIVATE_REASONING_CANARY")
            assert "PRIVATE_REASONING_CANARY" not in runtime.history.model_dump_json()
            assert "PRIVATE_REASONING_CANARY" not in json.dumps(receipts)
    asyncio.run(check())


@pytest.mark.parametrize("official", [False, True])
def test_repeated_blank_output_is_bounded_and_never_executes_tools(tmp_path, official):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return sse(" " * 128)

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model = CompatibleModel(ModelConfig(decision_transport="json", base_url="https://api.deepseek.com" if official else "http://localhost/v1",
                                               model="fixture", stream=True), client)
            workspace = Workspace(tmp_path)
            runtime = Runtime.new("write file", model, workspace, default_registry(workspace))
            assert (await runtime.run()).status == Status.WAITING_USER
            assert len(requests) == (3 if official else 2)
            assert not runtime.history.observations
    asyncio.run(check())


def test_old_empty_content_history_restores_compatible_request_without_repeating_filter(tmp_path):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        assert "response_format" not in requests[-1]
        return sse('{"kind":"respond","content":"recovered"}')

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model = CompatibleModel(ModelConfig(decision_transport="json", base_url="https://api.deepseek.com", model="deepseek-flash", stream=True), client)
            workspace = Workspace(tmp_path)
            runtime = Runtime.new("answer", model, workspace, default_registry(workspace))
            runtime.history.append("model_error", 0, error="Model returned empty JSON content; previous host message.")
            assert (await runtime.run()).status == Status.COMPLETED
            assert runtime.state.final_output == "recovered" and len(requests) == 1
    asyncio.run(check())


def test_unfiltered_svg_is_still_rejected_until_a_valid_json_decision(tmp_path):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return sse(" " * 20 if len(requests) == 1 else '<svg xmlns="http://www.w3.org/2000/svg"/>')

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model = CompatibleModel(ModelConfig(decision_transport="json", base_url="https://api.deepseek.com", model="deepseek-flash", stream=True), client)
            workspace = Workspace(tmp_path)
            runtime = Runtime.new("SVG", model, workspace, default_registry(workspace))
            assert (await runtime.run()).status == Status.WAITING_USER
            assert len(requests) == 3 and not runtime.history.observations
    asyncio.run(check())


def test_safe_response_metadata_does_not_crash_on_malformed_finish_reason():
    model = CompatibleModel(ModelConfig(decision_transport="json", base_url="http://localhost/v1", model="fixture"))
    model._record_response({"choices": [{"message": {"content": ""}, "finish_reason": {"unsafe": "value"}}]})
    assert model.last_response["finish_reason"] == "other"
    assert "unsafe" not in json.dumps(model.last_response)
