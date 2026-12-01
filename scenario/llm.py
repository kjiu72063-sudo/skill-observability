"""统一 LLM 客户端：live、record、replay 与受控 APIError fallback。"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import vcr
from openai import APIError, OpenAI


MATCH_ON = ["method", "scheme", "host", "port", "path", "query", "body"]
PII_PLACEHOLDERS = {
    "__SKILL_OBS_PHONE__": "phone",
    "__SKILL_OBS_ID_CARD__": "id_card",
}


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    args: dict


@dataclass(frozen=True)
class LlmResponse:
    content: str | None
    tool_calls: list[ToolCall]
    usage: tuple[int, int] | None = None


class UnifiedLlmClient:
    """同一 chat 接口下的 live/record/replay 客户端。

    ``fallback`` 只捕获 OpenAI APIError；其它异常保持原样传播。
    """

    def __init__(
        self,
        mode: str = "live",
        *,
        model: str,
        cassette_path: str | Path | None = None,
        fallback: Any | None = None,
        api_key: str | None = None,
        fixture_values: dict[str, str] | None = None,
        client_factory: Callable[..., Any] = OpenAI,
    ) -> None:
        if mode not in {"live", "record", "replay"}:
            raise ValueError("mode must be live, record, or replay")
        if mode != "live" and cassette_path is None:
            raise ValueError("cassette_path is required for record/replay")
        self.mode = mode
        self._model = model
        self._cassette_path = Path(cassette_path) if cassette_path else None
        self._fallback = fallback
        self._fixture_values = fixture_values or {}
        self._local_cassette = client_factory is not OpenAI
        key = api_key or os.environ.get("OPENAI_API_KEY") or "test-only-key"
        self._client = client_factory(api_key=key, max_retries=0)

    def chat(self, messages: list[dict], tools: list[dict]) -> LlmResponse:
        request_messages = _replace_fixture_values(messages, self._fixture_values)
        request_tools = _replace_fixture_values(tools, self._fixture_values)
        request_hash = _request_hash(self._model, request_messages, request_tools)
        try:
            if self.mode == "replay" and self._local_cassette:
                response = _load_local_cassette(self._cassette_path, request_hash)
            elif self.mode == "record" and self._local_cassette:
                response = self._request(request_messages, request_tools)
                _write_local_cassette(self._cassette_path, request_hash, response)
            elif self.mode == "live":
                response = self._request(request_messages, request_tools)
            else:
                with vcr.use_cassette(
                    str(self._cassette_path),
                    record_mode="all" if self.mode == "record" else "none",
                    match_on=MATCH_ON,
                    allow_playback_repeats=True,
                    filter_headers=("Authorization",),
                ):
                    response = self._request(request_messages, request_tools)
            parsed = _parse_response(response)
            return _restore_fixture_values(parsed, self._fixture_values)
        except APIError:
            if self._fallback is None:
                raise
            return self._fallback.chat(messages, tools)

    def _request(self, messages: list[dict], tools: list[dict]) -> Any:
        return self._client.chat.completions.create(
            model=self._model,
            messages=messages,
            tools=tools,
            temperature=0,
        )


def _request_hash(model: str, messages: list[dict], tools: list[dict]) -> str:
    body = json.dumps(
        {"model": model, "messages": messages, "tools": tools, "temperature": 0},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(body).hexdigest()


def _is_local_cassette(path: Path | None) -> bool:
    return path is not None and path.suffix.lower() == ".json"


def _write_local_cassette(path: Path, request_hash: str, response: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "format": "skill-observability-cassette-v1",
        "match_on": MATCH_ON,
        "requests": {request_hash: _response_to_json(response)},
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_local_cassette(path: Path, request_hash: str) -> Any:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("match_on") != MATCH_ON:
        raise ValueError("cassette match_on does not include body")
    try:
        return _response_from_json(payload["requests"][request_hash])
    except KeyError as exc:
        raise LookupError("cassette request body did not match") from exc


def _response_to_json(response: Any) -> dict:
    message = response.choices[0].message
    return {
        "content": message.content,
        "tool_calls": [
            {
                "id": call.id,
                "name": call.function.name,
                "arguments": call.function.arguments or "{}",
            }
            for call in (message.tool_calls or [])
        ],
        "usage": (
            {
                "prompt_tokens": response.usage.prompt_tokens,
                "completion_tokens": response.usage.completion_tokens,
            }
            if response.usage else None
        ),
    }


def _response_from_json(payload: dict) -> Any:
    message = type("Message", (), {})()
    message.content = payload["content"]
    message.tool_calls = []
    for raw in payload["tool_calls"]:
        call = type("Call", (), {})()
        call.id = raw["id"]
        call.function = type("Function", (), {})()
        call.function.name = raw["name"]
        call.function.arguments = raw["arguments"]
        message.tool_calls.append(call)
    response = type("Response", (), {})()
    response.choices = [type("Choice", (), {"message": message})()]
    usage = payload.get("usage")
    response.usage = type("Usage", (), usage)() if usage else None
    return response


def _parse_response(response: Any) -> LlmResponse:
    message = response.choices[0].message
    calls = [
        ToolCall(tc.id, tc.function.name, json.loads(tc.function.arguments or "{}"))
        for tc in (message.tool_calls or [])
    ]
    usage = None
    if response.usage:
        usage = (response.usage.prompt_tokens, response.usage.completion_tokens)
    return LlmResponse(message.content, calls, usage)


def _replace_fixture_values(value: Any, fixtures: dict[str, str]) -> Any:
    if isinstance(value, str):
        return next((token for token, key in PII_PLACEHOLDERS.items() if fixtures.get(key) == value), value)
    if isinstance(value, list):
        return [_replace_fixture_values(item, fixtures) for item in value]
    if isinstance(value, dict):
        return {key: _replace_fixture_values(item, fixtures) for key, item in value.items()}
    return value


def _restore_fixture_values(value: Any, fixtures: dict[str, str]) -> Any:
    if isinstance(value, str):
        return next((fixtures[key] for token, key in PII_PLACEHOLDERS.items() if value == token and key in fixtures), value)
    if isinstance(value, list):
        return [_restore_fixture_values(item, fixtures) for item in value]
    if isinstance(value, dict):
        return {key: _restore_fixture_values(item, fixtures) for key, item in value.items()}
    if isinstance(value, LlmResponse):
        return LlmResponse(value.content, [_restore_fixture_values(call, fixtures) for call in value.tool_calls], value.usage)
    if isinstance(value, ToolCall):
        return ToolCall(value.call_id, value.name, _restore_fixture_values(value.args, fixtures))
    return value
