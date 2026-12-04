"""Chat Completions transport for DeepSeek, relays and local compatible servers.

Official DeepSeek defaults to native function calls; other servers keep JSON Decisions.
One generate call is one HTTP request; no invisible retries or router calls.
"""
import asyncio
import codecs
import hashlib
import json
from urllib.parse import urlsplit
import httpx
from pydantic import ValidationError

from kong.config import ModelConfig
from kong.context import Context
from kong.continuity.contracts import ContextPacket
from kong.contracts import DECISION_ADAPTER, Decision
from kong.models.base import ModelError, ModelProtocolError
from kong.models.diagnostics import protocol_diagnostics


class CompatibleModel:
    def __init__(self, config: ModelConfig, client: httpx.AsyncClient | None = None):
        self.config = config
        self._client = client
        self._memory_proposal = None
        self.last_usage = {}
        self.on_stream = lambda data: None
        self.on_request = lambda stage, data: None
        self.last_response = {}
        self._stream_reasoning_chars = 0
        self._json_filter_bypassed = False
        self._tool_definitions = []
        self._decision_schema = None
        self._native_names = set()

    def prepare_protocol(self, definitions, schema):
        self._tool_definitions = definitions
        self._decision_schema = schema

    @property
    def native_tools(self):
        return self.config.effective_decision_transport == "native_tools"

    def recover_json_filter(self):
        """One visible, budgeted fallback; never dispatch another request here."""
        if (not self.native_tools and self.config.json_mode and not self._json_filter_bypassed
                and urlsplit(self.config.base_url).hostname == "api.deepseek.com"):
            self._json_filter_bypassed = True
            return {"reason": "provider_json_filter_bypassed", "json_mode": False,
                    "validation": "strict_host_decision_schema", "attempt": 1, "limit": 1}
        return None

    @property
    def effective_json_mode(self):
        return not self.native_tools and self.config.json_mode and not self._json_filter_bypassed

    def take_memory_delta(self):
        proposal, self._memory_proposal = self._memory_proposal, None
        return proposal

    async def generate(self, context: Context | ContextPacket) -> Decision:
        self._memory_proposal = None
        payload = {"model": self.config.model, "messages": context.messages,
                   "stream": self.config.stream, "max_tokens": self.config.max_tokens}
        if self.native_tools:
            from kong.models.native_tools import function_catalog, native_messages
            payload["tools"], self._native_names = function_catalog(self._tool_definitions, self._decision_schema)
            payload["messages"] = native_messages(context.messages)
            # DeepSeek rejects required/named tool_choice in thinking mode.
            payload["tool_choice"] = "required" if self.config.thinking_mode == "disabled" else "auto"
            budget = getattr(context, "budget", None)
            if budget:
                from kong.continuity.compiler import token_estimate
                used = sum(token_estimate(json.dumps(m, ensure_ascii=False)) for m in payload["messages"])
                used += token_estimate(json.dumps(payload["tools"], ensure_ascii=False))
                if used > budget.input_tokens:
                    raise ModelError("Native tool schemas and context exceed the input budget.", category="configuration")
        if self.config.stream:
            payload["stream_options"] = {"include_usage": True}
        self.last_usage = {}
        self.last_response = {}
        self._stream_reasoning_chars = 0
        if self.config.enable_thinking is not None:
            payload["enable_thinking"] = self.config.enable_thinking
        if self.config.thinking_mode is not None:
            payload["thinking"] = {"type": self.config.thinking_mode}
        if self.config.reasoning_effort is not None:
            payload["reasoning_effort"] = self.config.reasoning_effort
        if self.effective_json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {"Content-Type": "application/json"}
        key = self.config.api_key.get_secret_value()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        endpoint = self.config.base_url + "/chat/completions"
        try:
            if self._client:
                body = await self._request(self._client, endpoint, payload, headers)
            else:
                async with httpx.AsyncClient(follow_redirects=False) as client:
                    body = await self._request(client, endpoint, payload, headers)
        except (httpx.TimeoutException, TimeoutError):
            raise ModelError("Model request timed out. Check the service or raise the profile timeout.", category="timeout", retryable=True) from None
        except httpx.HTTPError:
            raise ModelError("Cannot connect to the model service. Check base_url and network.", category="connection", retryable=True) from None
        self._record_response(body)
        return self._parse(body)

    def _record_response(self, body):
        choices = body.get("choices", []) if isinstance(body, dict) else []
        choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        content = message.get("content")
        reasoning = message.get("reasoning_content")
        finish = choice.get("finish_reason")
        usage = body.get("usage", {}) if isinstance(body, dict) else {}
        calls = message.get("tool_calls") if isinstance(message.get("tool_calls"), list) else []
        from kong.models.native_tools import CONTROLS
        safe_names = self._native_names | set(CONTROLS)
        self.last_response = {
            "finish_reason": finish if finish is None or isinstance(finish, str) and finish in {"stop", "length", "tool_calls", "content_filter"} else "other",
            "content_chars": len(content) if isinstance(content, str) else 0,
            "non_whitespace_chars": len(content.strip()) if isinstance(content, str) else 0,
            "reasoning_chars": len(reasoning) if isinstance(reasoning, str) else self._stream_reasoning_chars,
            "json_mode": self.effective_json_mode,
            "decision_transport": self.config.effective_decision_transport,
            "tool_call_count": len(message.get("tool_calls") or []) if isinstance(message.get("tool_calls"), list) else 0,
            "tool_call_names": [c["function"]["name"] for c in calls[:8]
                                if isinstance(c, dict) and isinstance(c.get("function"), dict)
                                and isinstance(c["function"].get("name"), str)
                                and c["function"]["name"] in safe_names],
            "usage": {key: value for key, value in usage.items()
                      if key in {"prompt_tokens", "completion_tokens", "total_tokens"}
                      and type(value) is int and value >= 0} if isinstance(usage, dict) else {},
        }
        # Counts and fixed protocol labels only; no response text or raw reasoning.
        self._notify_request("response_received", self.last_response)

    def _notify_request(self, stage, data):
        try:
            self.on_request(stage, data)
        except Exception:
            pass  # Observer failure never changes the transport decision.

    def _check_status(self, response):
        if response.status_code == 200:
            self._notify_request("delivered", {"http_status": 200, "delivery_known": "yes"})
        if response.status_code != 200:
            hints = {401: "Check the API key environment variable.", 403: "Access denied by the provider.",
                     402: "Check account payment/quota status with the provider.",
                     404: "Check base_url and model name.", 429: "Provider rate limit or quota reached.",
                     400: "Check model name and JSON mode support (json_mode=false for unsupported servers)."}
            status = response.status_code
            category = {400:"configuration", 401:"authentication", 402:"billing", 403:"access", 404:"configuration",
                        408:"timeout", 429:"rate_limit"}.get(status, "configuration" if 300 <= status < 500 else "service_http")
            if status == 429:
                try:
                    body = response.json()
                    error = body.get("error") if isinstance(body, dict) else None
                    code = error.get("code") if isinstance(error, dict) else None
                    if isinstance(code, str) and code in {"insufficient_quota", "insufficient_balance", "quota_exceeded"}:
                        category = "billing"
                except ValueError:
                    pass
            try:
                delay = float(response.headers.get("retry-after", "0"))
            except ValueError:
                delay = 0
            raise ModelError(f"Model service HTTP {status}. " + hints.get(status, "Check provider availability."),
                             category=category, retryable=category != "billing" and (status in {408, 429} or status >= 500),
                             status_code=status, retry_after=delay)

    async def _request(self, client, endpoint, payload, headers):
        # Total wall-clock deadline also bounds a server sending endless heartbeat lines.
        async with asyncio.timeout(self.config.timeout):
            self._notify_request("dispatched", {"model": self.config.model,
                "max_tokens": self.config.max_tokens, "stream": self.config.stream,
                "thinking_mode": self.config.thinking_mode,
                "reasoning_effort": self.config.reasoning_effort,
                "json_mode": self.effective_json_mode,
                "decision_transport": self.config.effective_decision_transport,
                "tool_count": len(payload.get("tools", [])),
                # The trace's message_sha256 refers to the compiled host packet;
                # identify the actual provider projection separately, without text.
                "transport_message_sha256": hashlib.sha256(json.dumps(payload["messages"],
                    ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
                "tool_schema_sha256": hashlib.sha256(json.dumps(payload.get("tools", []),
                    ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
                "timeout": self.config.timeout})
            if not self.config.stream:
                response = await client.post(endpoint, json=payload, headers=headers, timeout=self.config.timeout)
                self._check_status(response)
                try:
                    return response.json()
                except ValueError:
                    raise ModelProtocolError("Invalid provider response JSON.") from None
            async with client.stream("POST", endpoint, json=payload, headers=headers, timeout=self.config.timeout) as response:
                if response.status_code != 200:
                    await response.aread()
                self._check_status(response)
                if "text/event-stream" not in response.headers.get("content-type", ""):
                    await response.aread()
                    try:
                        return response.json()
                    except ValueError:
                        raise ModelProtocolError("Invalid provider response JSON.") from None
                return await self._read_stream(response)

    async def _read_stream(self, response):
        parts, usage, finish = [], {}, None
        calls = {}
        reasoning_size = 0
        size, received, done, lines = 0, 0, False, []
        async for line in self._bounded_lines(response):
            if line.startswith("data:"):
                lines.append(line[5:].lstrip())
            elif line == "" and lines:
                value, lines = "\n".join(lines), []
                if value == "[DONE]":
                    done = True
                    break
                try:
                    chunk = json.loads(value)
                    if not isinstance(chunk, dict) or "error" in chunk:
                        raise ValueError()
                    if isinstance(chunk.get("usage"), dict):
                        usage = chunk["usage"]
                    choices = chunk.get("choices", [])
                    for choice in choices:
                        if choice.get("index", 0) != 0:
                            continue
                        delta = choice.get("delta", {})
                        content = delta.get("content") or ""
                        reasoning = delta.get("reasoning_content") or ""
                        if not isinstance(content, str) or not isinstance(reasoning, str):
                            raise ValueError()
                        size += len(content)
                        received += len(content) + len(reasoning)
                        reasoning_size += len(reasoning)
                        fragments = delta.get("tool_calls") or []
                        if not isinstance(fragments, list) or fragments and not self.native_tools:
                            raise ValueError()
                        from kong.models.native_tools import merge_delta
                        for fragment in fragments:
                            added = merge_delta(calls, fragment)
                            received += added
                            size += added
                        if received > 1_000_000:
                            raise ModelError("Model stream exceeded the bounded response limit.", category="configuration")
                        parts.append(content)
                        finish = choice.get("finish_reason") or finish
                        if content or reasoning or fragments:
                            # Raw fragments are unvalidated and may contain secrets or partial actions.
                            self.on_stream({"received_chars": received, "decision_chars": size})
                except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                    raise ModelProtocolError("Invalid provider stream event.") from None
        self.last_usage = {k: v for k, v in usage.items()
                           if k in {"prompt_tokens", "completion_tokens", "total_tokens"} and type(v) is int and v >= 0}
        self._stream_reasoning_chars = reasoning_size
        if done and finish == "length":
            raise self._truncated()
        allowed_finish = {"stop", "tool_calls"} if self.native_tools else {"stop"}
        if not done or finish not in allowed_finish:
            raise ModelProtocolError("Incomplete model stream; no decision authorized.")
        message = {"content": "".join(parts)}
        if calls:
            if sorted(calls) != list(range(len(calls))):
                raise ModelProtocolError("Incomplete native call indices; no decision authorized.")
            message["tool_calls"] = [calls[i] for i in sorted(calls)]
        return {"choices": [{"message": message, "finish_reason": finish}], "usage": usage}

    async def _bounded_lines(self, response):
        decoder = codecs.getincrementaldecoder("utf-8")("strict")
        buffered, byte_count = "", 0
        # SSE framing/metadata is repeated per fragment and is much larger than
        # decoded text. A fixed 4 MB wire cap cut off valid DeepSeek thinking
        # responses long before their configured output budget. Keep a bounded
        # wire budget separate from the 1M decoded-character and 128K line caps.
        wire_limit = max(4_000_000, self.config.max_tokens * 2048)
        try:
            async for data in response.aiter_bytes():
                byte_count += len(data)
                if byte_count > wire_limit:
                    raise ModelError("Provider SSE traffic exceeded the bounded wire budget; no decision authorized.",
                                     category="configuration")
                buffered += decoder.decode(data)
                while "\n" in buffered:
                    line, buffered = buffered.split("\n", 1)
                    if len(line) > 128000:
                        raise ModelProtocolError("Provider stream line exceeds the bounded event limit.")
                    yield line.rstrip("\r")
                if len(buffered) > 128000:
                    raise ModelProtocolError("Provider stream line exceeds the bounded event limit.")
            buffered += decoder.decode(b"", final=True)
            if buffered:
                yield buffered.rstrip("\r")
        except UnicodeError:
            raise ModelProtocolError("Provider stream is not valid UTF-8.") from None

    def _parse(self, body):
        try:
            if not isinstance(body, dict):
                raise ValueError("Expected response object")
            usage = body.get("usage", {})
            if isinstance(usage, dict):
                self.last_usage = {k:v for k,v in usage.items()
                                   if k in {"prompt_tokens", "completion_tokens", "total_tokens"} and type(v) is int and v >= 0}
            choice = body["choices"][0]
            if not isinstance(choice, dict):
                raise ValueError("Expected choice object")
            if choice.get("finish_reason") == "length":
                raise self._truncated()
            allowed_finish = {"stop", "tool_calls"} if self.native_tools else {None, "stop"}
            if choice.get("finish_reason") not in allowed_finish:
                raise ModelProtocolError("Model response did not finish normally; no decision authorized.")
            if self.native_tools:
                from kong.models.native_tools import parse_calls
                return parse_calls(choice["message"], self._native_names)
            content = choice["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                filtered_blank = (isinstance(content, str) and bool(content) and self.effective_json_mode
                                  and urlsplit(self.config.base_url).hostname == "api.deepseek.com")
                raise ModelProtocolError(
                    f"模型正常结束，但 content 只有 {len(content) if isinstance(content, str) else 0} 个空白字符，未获得可执行决策。"
                    + ("服务端 JSON 过滤可能把输出替换为空格；将尝试移除该过滤并保留宿主 JSON 校验。" if filtered_blank
                       else "这不代表输出预算已耗尽；请检查响应格式。"),
                    [{"path": "$", "code": "provider_json_blank" if filtered_blank else "empty_content"}],
                )
            content = content.strip()
            if content.startswith("```json\n") and content.endswith("```"):
                content = content[8:-3].strip()
            envelope = json.loads(content)
            if not isinstance(envelope, dict):
                raise ValueError("Decision must be an object")
            proposal = envelope.pop("memory_delta", None)
            from kong.runtime.metrics import measure
            with measure("validation_seconds"):
                decision = DECISION_ADAPTER.validate_python(envelope)
            # Auxiliary memory is validated by the ContextEngine after normal
            # runtime handling. An invalid delta must not invalidate a decision.
            self._memory_proposal = proposal
            return decision
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError, ValidationError) as exc:
            diagnostics = protocol_diagnostics(exc)
            detail = ", ".join(d["path"] + ":" + d["code"] + ("; " + d["hint"] if "hint" in d else "") for d in diagnostics)
            instruction = ("Return valid native function arguments matching the supplied schemas."
                           if self.native_tools else "Return exactly one decision matching the supplied schema, without extra fields.")
            raise ModelProtocolError(f"Invalid Kong decision JSON ({detail}). " + instruction, diagnostics) from None

    def _truncated(self):
        return ModelProtocolError(
            f"模型输出达到 {self.config.max_tokens} tokens 上限，未执行不完整的指令。"
            "请在模型设置中提高最大输出；简单任务可关闭思考模式。保存后点击重试。",
            [{"path": "$", "code": "output_truncated"}],
        )
