"""Provider protocol tests use synthetic HTTP responses and no real credentials."""
import asyncio
import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from kong.application.contracts import ModelSetup
from kong.application.service import ApplicationService
from kong.config import ModelConfig, load_config
from kong.context import Context
from kong.models.base import ModelProtocolError
from kong.models.compatible import CompatibleModel


@pytest.mark.parametrize("model_id", ["deepseek-chat", "deepseek-reasoner", "deepseek-flash", "deepseek-v4-pro"])
@pytest.mark.parametrize("stream", [False, True])
def test_deepseek_json_decisions_with_separate_reasoning(model_id, stream):
    requests = []
    decision = json.dumps({"kind": "respond", "content": "verified answer"})
    def handler(request):
        payload = json.loads(request.content)
        requests.append(payload)
        assert "tools" not in payload and "reasoning_content" not in json.dumps(payload)
        assert payload["model"] == model_id
        assert payload["response_format"] == {"type": "json_object"}
        if model_id in {"deepseek-flash", "deepseek-v4-pro"}:
            assert payload["thinking"] == {"type": "enabled"}
            assert payload["reasoning_effort"] == "high"
        else:
            assert "thinking" not in payload and "reasoning_effort" not in payload
        if stream:
            chunks = [
                {"choices": [{"index": 0, "delta": {"reasoning_content": "PRIVATE_REASONING"}, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {"content": decision}, "finish_reason": "stop"}]},
                {"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}},
            ]
            data = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n"
            return httpx.Response(200, text=data, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={"choices": [{"message": {"content": decision, "reasoning_content": "PRIVATE_REASONING"},
                                                      "finish_reason": "stop"}]})
    async def scenario():
        options = {"thinking_mode": "enabled", "reasoning_effort": "high"} if model_id in {"deepseek-flash", "deepseek-v4-pro"} else {}
        config = ModelConfig(base_url="https://api.deepseek.com", model=model_id, stream=stream, decision_transport="json", **options)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model = CompatibleModel(config, client)
            progress = []
            model.on_stream = progress.append
            result = await model.generate(Context([{"role": "user", "content": "Return one JSON decision"}]))
            assert result.content == "verified answer"
            assert "PRIVATE_REASONING" not in json.dumps(progress)
    asyncio.run(scenario())
    assert len(requests) == 1


@pytest.mark.parametrize("content,finish", [("   ", "stop"), ("", "length"), ('{"kind":"respond","content":"no"}', "content_filter")])
def test_blank_truncated_and_abnormal_deepseek_outputs_are_repairable(content, finish):
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={
            "choices": [{"message": {"content": content, "reasoning_content": "private"}, "finish_reason": finish}]
        }))) as client:
            with pytest.raises(ModelProtocolError):
                await CompatibleModel(ModelConfig(base_url="https://api.deepseek.com", model="deepseek-reasoner"), client).generate(Context([]))
    asyncio.run(scenario())


def test_local_settings_preserve_model_controls_and_budget_on_save_and_restart(tmp_path):
    async def scenario():
        async with ApplicationService(tmp_path) as app:
            await app.configure_model(ModelSetup(command_id="model", provider="deepseek", base_url="https://api.deepseek.com",
                model="deepseek-v4-pro", thinking_mode="enabled", reasoning_effort="high", stream=True,
                max_tokens=32768, timeout=300, context_window_tokens=1048576))
            await app.configure_model(ModelSetup(command_id="rename", provider="deepseek", base_url="https://api.deepseek.com",
                model="deepseek-flash"))
            assert app.config.max_tokens == 32768 and app.config.timeout == 300
            assert app.config.reasoning_effort == "high" and app.config.stream
            assert app.model_status()["thinking_mode"] == "enabled"
        async with ApplicationService(tmp_path) as app:
            assert app.config.model == "deepseek-flash" and app.config.reasoning_effort == "high"
            assert app.config.max_tokens == 32768
            assert "api_key" not in json.loads((tmp_path / "model-config.json").read_text(encoding="utf-8"))
    asyncio.run(scenario())


def test_example_profiles_load_exact_provider_dialects():
    path = Path(__file__).resolve().parents[1] / "kong.example.toml"
    regular = load_config(path, "deepseek")
    thinking = load_config(path, "deepseek-thinking")
    legacy = load_config(path, "deepseek-reasoner")
    assert regular.model == "deepseek-flash" and regular.thinking_mode == "enabled"
    assert regular.reasoning_effort == "low" and regular.max_tokens == 65536
    assert load_config(path, "deepseek-fast").thinking_mode == "disabled"
    assert thinking.model == "deepseek-v4-pro" and thinking.reasoning_effort == "high"
    assert legacy.thinking_mode is None and legacy.reasoning_effort is None


def test_disabled_thinking_does_not_accept_a_reasoning_effort():
    with pytest.raises(ValidationError):
        ModelConfig(base_url="https://api.deepseek.com", model="deepseek-flash", thinking_mode="disabled", reasoning_effort="high")


def test_saved_gui_model_wins_over_implicit_toml_but_explicit_profile_wins(tmp_path, monkeypatch):
    from kong.application.local_cli import model_configuration
    from kong.cli import parser
    monkeypatch.chdir(tmp_path)
    (tmp_path / "model-config.json").write_text("{}", encoding="utf-8")
    (tmp_path / "kong.local.toml").write_text('default_profile="relay"\n[profiles.relay]\nbase_url="http://localhost/v1"\nmodel="relay-id"\n', encoding="utf-8")
    args = parser().parse_args(["local", "serve", "--data-root", str(tmp_path)])
    assert model_configuration(args) is None
    args = parser().parse_args(["--profile", "relay", "local", "serve", "--data-root", str(tmp_path)])
    assert model_configuration(args).model == "relay-id"
    args = parser().parse_args(["--config", str(tmp_path / "kong.local.toml"), "local", "serve", "--data-root", str(tmp_path)])
    assert model_configuration(args).model == "relay-id"


@pytest.mark.parametrize("old_budget,expected", [(True, (8192, 180)), (False, (16384, 240))])
def test_only_known_legacy_deepseek_gui_budget_is_upgraded(tmp_path, old_budget, expected):
    config = ModelConfig(base_url="https://api.deepseek.com", model="deepseek-flash",
                         max_tokens=1400 if old_budget else 16384, timeout=45 if old_budget else 240)
    (tmp_path / "model-config.json").write_text(json.dumps(config.model_dump(mode="json")), encoding="utf-8")
    async def scenario():
        async with ApplicationService(tmp_path) as app:
            assert (app.config.max_tokens, app.config.timeout) == expected
    asyncio.run(scenario())
