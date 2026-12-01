from __future__ import annotations

from dataclasses import dataclass


@dataclass
class FakeMessage:
    content: str | None = None
    tool_calls: list = None


@dataclass
class FakeChoice:
    message: FakeMessage


@dataclass
class FakeUsage:
    prompt_tokens: int = 1
    completion_tokens: int = 1


@dataclass
class FakeResponse:
    choices: list
    usage: FakeUsage | None = None


class FakeCompletions:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response


class FakeClient:
    def __init__(self, response=None, error=None):
        self.chat = type("Chat", (), {})()
        self.chat.completions = FakeCompletions(response=response, error=error)
