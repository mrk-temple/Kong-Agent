"""Explicit profiles; secrets come from environment or a referenced local file."""
import os
from pathlib import Path
import tomllib
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator

from kong.contracts import Contract


class ModelConfig(Contract):
    base_url: str
    model: str = Field(min_length=1)
    api_key: SecretStr = Field(default=SecretStr(""), exclude=True, repr=False)
    api_key_file: str | None = None
    api_key_label: Literal["deepseek", "mimo"] | None = None
    json_mode: bool = True
    decision_transport: Literal["auto", "json", "native_tools"] = "auto"
    stream: bool = False
    enable_thinking: bool | None = None
    thinking_mode: Literal["enabled", "disabled"] | None = None
    reasoning_effort: Literal["low", "high", "max"] | None = None
    timeout: float = Field(default=90, gt=0, le=600)
    max_tokens: int = Field(default=4096, ge=128, le=131072)
    context_window_tokens: int = Field(default=65536, gt=0)

    @property
    def effective_decision_transport(self) -> str:
        if self.decision_transport != "auto":
            return self.decision_transport
        return "native_tools" if urlsplit(self.base_url).hostname == "api.deepseek.com" else "json"

    @model_validator(mode="after")
    def valid_context_window(self):
        if self.enable_thinking is not None and self.thinking_mode is not None:
            raise ValueError("Select only one provider thinking control")
        if self.reasoning_effort is not None and (self.thinking_mode == "disabled" or self.enable_thinking is False):
            raise ValueError("reasoning_effort cannot be used with disabled thinking")
        if self.max_tokens >= self.context_window_tokens:
            raise ValueError("context_window_tokens must exceed max_tokens")
        if self.api_key_file:
            from kong.credentials import read_api_key_file
            filename = str(Path(self.api_key_file).resolve())
            label = self.api_key_label or "deepseek"
            key = read_api_key_file(filename, label)
            # Contract validates assignments; normal setattr here would recurse.
            object.__setattr__(self, "api_key_file", filename)
            object.__setattr__(self, "api_key_label", label)
            object.__setattr__(self, "api_key", key)
        return self

    @field_validator("base_url")
    @classmethod
    def valid_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("base_url must be an HTTP(S) URL")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("base_url cannot contain credentials, query, or fragment")
        return value.rstrip("/")


def load_config(path: Path, profile: str | None = None) -> ModelConfig:
    if not path.exists():
        raise ValueError(f"Config not found: {path}. Copy kong.example.toml to kong.local.toml and select a profile.")
    data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    selected = profile or data.get("default_profile", "deepseek")
    profiles = data.get("profiles", {})
    if selected not in profiles:
        raise ValueError(f"Unknown model profile: {selected}")
    raw = dict(profiles[selected])
    key_env = raw.pop("api_key_env", "KONG_API_KEY")
    if "api_key" in raw:
        raise ValueError("Use api_key_env; do not put plaintext API keys in TOML")
    if raw.get("api_key_file"):
        raw["api_key_file"] = str((path.parent / raw["api_key_file"]).resolve())
    return ModelConfig(**raw, api_key=SecretStr(os.environ.get(key_env, "")))
