"""可暂停的客服场景运行时（I2）。

一次运行只拥有一个 SDK 根 span；``advance`` 是唯一推进入口，每次调用只
消费一个 scripted LLM 阶段。暂停发生在 Python 控制流边界，而不是 sleep。
"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from typing import Any

from scenario.customer_service.agent import run_customer_service_stage
from scenario.customer_service.config import AGENT_ID, DEMO_USER_MESSAGE, SYSTEM_PROMPT
from skill_observability.sdk import ObservabilitySdk, SpanHandle


@dataclass(frozen=True)
class StageResult:
    """一次推进的可见结果；不携带工具参数或 PII。"""

    trace_id: str
    stage: int
    answer: str | None
    done: bool


class CustomerServiceRun:
    """同一 trace 内按三拍推进客服主线。

    构造对象不会创建业务 trace。首次 ``advance`` 才进入根 span；根 span
    在第三拍 block 后退出，或在 scripted LLM 提前返回终态时退出。
    """

    def __init__(
        self,
        sdk: ObservabilitySdk,
        llm: Any,
        user_message: str = DEMO_USER_MESSAGE,
    ) -> None:
        self._sdk = sdk
        self._llm = llm
        self._messages: list[dict] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_message},
        ]
        self._stack: ExitStack | None = None
        self._root: SpanHandle | None = None
        self._stage = 0
        self._done = False
        self._last_result: StageResult | None = None

    @property
    def trace_id(self) -> str | None:
        return self._root.trace_id if self._root is not None else None

    @property
    def stage(self) -> int:
        return self._stage

    @property
    def done(self) -> bool:
        return self._done

    def advance(self, signal: Any = None) -> StageResult:
        """消费一个推进信号；完成后重复调用返回同一结果。"""
        del signal
        if self._last_result is not None and self._done:
            return self._last_result

        if self._stack is None:
            self._stack = ExitStack()
            self._root = self._stack.enter_context(self._sdk.agent_run(AGENT_ID))

        answer, blocked_trace_id = run_customer_service_stage(
            self._sdk, self._llm, self._messages
        )
        self._stage += 1
        trace_id = self._root.trace_id
        blocked = blocked_trace_id is not None
        self._done = blocked or answer is not None or self._stage >= 3
        if self._done:
            self._stack.close()
            self._stack = None
        self._last_result = StageResult(trace_id, self._stage, answer, self._done)
        return self._last_result

    on_enter = advance

    def close(self) -> None:
        """显式结束尚未完成的运行；不会创建额外业务 span。"""
        if self._stack is not None:
            self._stack.close()
            self._stack = None
        self._done = True
