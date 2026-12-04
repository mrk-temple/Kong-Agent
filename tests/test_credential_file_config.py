"""Provider selection, secret-free persistence, and real request settings regressions."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from kong.application.contracts import ModelSetup
from kong.application.local_cli import model_configuration
from kong.application.service import ApplicationService
from kong.config import ModelConfig, load_config
from kong.credentials import read_api_key_file
from kong.models.compatible import CompatibleModel


@pytest.mark.parametrize("label", ["DeepSeek API Key", "DEEPSEEK_API_KEY", "deepseekapikey", "DeepSeek"])
def test_multi_provider_file_selects_only_labeled_deepseek_key(tmp_path, label):
    source = tmp_path / "api.txt"
    key = "sk-offline-canary-01"
    source.write_text("sk-offline-canary-02\n\n" + label + "：" + key, encoding="utf-8")
    secret = read_api_key_file(source)
    assert secret.get_secret_value() == key
    assert key not in str(secret)
    source.write_text(source.read_text(encoding="utf-8") + "\nDeepSeek: sk-offline-canary-03", encoding="utf-8")
    with pytest.raises(ValueError, match="exactly one"):
        read_api_key_file(source)


def test_gui_file_reference_survives_restart_and_inline_key_detaches_it(tmp_path):
    source = tmp_path / "keys.txt"
    first, second = "sk-offline-canary-04", "sk-offline-canary-05"
    source.write_text("DeepSeek API Key: " + first, encoding="utf-8")
    root = tmp_path / "app"

    async def check():
        async with ApplicationService(root) as app:
            status = await app.configure_model(ModelSetup(command_id="configure", provider="DeepSeek",
                base_url="https://api.deepseek.com", model="deepseek-flash", api_key_file=str(source),
                thinking_mode="enabled", reasoning_effort="low", stream=True, max_tokens=65536,
                context_window_tokens=1048576, timeout=300))
            assert status["api_key_file"] == str(source.resolve())
            assert app.config.api_key.get_secret_value() == first
            assert first not in json.dumps(status)
        persisted = (root / "model-config.json").read_text(encoding="utf-8")
        assert first not in persisted and '"api_key":' not in persisted
        source.write_text("DeepSeek API Key: " + second, encoding="utf-8")
        async with ApplicationService(root) as app:
            assert app.config.api_key.get_secret_value() == second
            assert app.config.reasoning_effort == "low" and app.config.max_tokens == 65536
            await app.configure_model(ModelSetup(command_id="inline", provider="DeepSeek",
                base_url=app.config.base_url, model=app.config.model, api_key=SecretStr(first)))
            assert app.config.api_key_file is None and app.config.api_key.get_secret_value() == first
        assert first not in (root / "model-config.json").read_text(encoding="utf-8")
    asyncio.run(check())


def test_cli_and_toml_file_references_use_same_provider_reader(tmp_path):
    source = tmp_path / "api.txt"
    source.write_text("DeepSeek API Key: sk-offline-canary-06", encoding="utf-8")
    args = SimpleNamespace(api_file=source, api_provider="deepseek")
    config = model_configuration(args)
    assert config.api_key_file == str(source.resolve()) and config.thinking_mode == "enabled"
    assert config.reasoning_effort == "low" and config.max_tokens == 65536
    path = tmp_path / "kong.toml"
    path.write_text('[profiles.deepseek]\nbase_url="https://api.deepseek.com"\nmodel="deepseek-flash"\napi_key_file="api.txt"\n', encoding="utf-8")
    assert load_config(path).api_key.get_secret_value() == config.api_key.get_secret_value()
    source.write_text("Mimo API Key: mimo-canary-1234567890123456", encoding="utf-8")
    args.api_provider = "mimo"
    assert model_configuration(args).api_key_label == "mimo"


def test_connection_check_does_not_silently_reduce_thinking_budget(tmp_path, monkeypatch):
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        assert body["max_tokens"] == 65536 and body["stream"] is True
        assert body["thinking"] == {"type": "enabled"} and body["reasoning_effort"] == "low"
        # CompatibleModel also accepts a provider returning JSON to a streaming request.
        assert body["tool_choice"] == "auto" and "response_format" not in body
        assert "kong_respond" in {tool["function"]["name"] for tool in body["tools"]}
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [{
            "id": "connect-fixture", "type": "function",
            "function": {"name": "kong_respond", "arguments": json.dumps({"content": "ok"})},
        }]}, "finish_reason": "tool_calls"}]})

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            monkeypatch.setattr("kong.application.service.CompatibleModel", lambda config: CompatibleModel(config, client))
            config = ModelConfig(base_url="https://api.deepseek.com", model="deepseek-flash", stream=True,
                max_tokens=65536, context_window_tokens=1048576, thinking_mode="enabled", reasoning_effort="low")
            async with ApplicationService(tmp_path, model_config=config) as app:
                assert (await app.connection_test("test"))["status"] == "connected"
    asyncio.run(check())
    assert len(requests) == 1
