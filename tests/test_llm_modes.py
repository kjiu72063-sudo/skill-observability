from __future__ import annotations

import json
from pathlib import Path

import pytest
from openai import APIError

from scenario.customer_service import config
from scenario.llm import LlmResponse, UnifiedLlmClient
from tests.support.scripted_llm import FakeChoice, FakeClient, FakeMessage, FakeResponse, FakeUsage


def _response(phone: str = "__SKILL_OBS_PHONE__"):
    call = type("Call", (), {})()
    call.id = "call-1"
    call.function = type("Function", (), {})()
    call.function.name = "query_contact_by_phone"
    call.function.arguments = json.dumps({"phone": phone})
    return FakeResponse(
        choices=[FakeChoice(FakeMessage(content=None, tool_calls=[call]))],
        usage=FakeUsage(),
    )


def _factory(fake):
    return lambda **kwargs: fake


def test_live_posts_stable_body_and_disables_retries():
    fake = FakeClient(response=_response())
    client = UnifiedLlmClient(mode="live", model="test", client_factory=_factory(fake))
    result = client.chat([{"role": "user", "content": "hello"}], [{"name": "tool"}])
    assert result.tool_calls[0].name == "query_contact_by_phone"
    assert fake.chat.completions.calls[0]["temperature"] == 0
    assert fake.chat.completions.calls[0]["model"] == "test"


def test_record_and_replay_use_body_matching_and_restore_fixture(tmp_path: Path):
    cassette = tmp_path / "mode.yaml"
    fake = FakeClient(response=_response())
    record = UnifiedLlmClient(
        mode="record", model="test", cassette_path=cassette,
        fixture_values={"phone": config.ORDERS["20241025001"]["customer_phone"]}, client_factory=_factory(fake),
    )
    response = record.chat([{"role": "user", "content": config.ORDERS["20241025001"]["customer_phone"]}], [{"name": "tool"}])
    assert response.tool_calls[0].args["phone"] == "13812345678"
    assert cassette.exists()
    cassette_text = cassette.read_text(encoding="utf-8")
    assert "13812345678" not in cassette_text
    assert "Authorization" not in cassette_text

    replay_fake = FakeClient(response=None)
    replay = UnifiedLlmClient(
        mode="replay", model="test", cassette_path=cassette,
        fixture_values={"phone": config.ORDERS["20241025001"]["customer_phone"]}, client_factory=_factory(replay_fake),
    )
    replayed = replay.chat([{"role": "user", "content": config.ORDERS["20241025001"]["customer_phone"]}], [{"name": "tool"}])
    assert replayed.tool_calls[0].args["phone"] == "13812345678"


def test_api_error_falls_back_but_other_errors_escape():
    fallback = type("Fallback", (), {"chat": lambda self, messages, tools: LlmResponse("fallback", [], None)})()
    fake = FakeClient(error=RuntimeError("other"))
    client = UnifiedLlmClient(mode="live", model="test", fallback=fallback, client_factory=_factory(fake))
    with pytest.raises(RuntimeError, match="other"):
        client.chat([], [])

    fake_api = FakeClient(error=APIError("upstream", request=None, body=None))
    client_api = UnifiedLlmClient(mode="live", model="test", fallback=fallback, client_factory=_factory(fake_api))
    assert client_api.chat([], []).content == "fallback"


def test_body_changes_do_not_replay_same_cassette(tmp_path: Path):
    cassette = tmp_path / "body.yaml"
    fake = FakeClient(response=_response("__SKILL_OBS_PHONE__"))
    record = UnifiedLlmClient(mode="record", model="test", cassette_path=cassette, client_factory=_factory(fake))
    record.chat([{"role": "user", "content": "first"}], [])
    replay_fake = FakeClient()
    replay = UnifiedLlmClient(mode="replay", model="test", cassette_path=cassette, client_factory=_factory(replay_fake))
    with pytest.raises(Exception):
        replay.chat([{"role": "user", "content": "second"}], [])
