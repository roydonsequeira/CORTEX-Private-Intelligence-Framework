"""Unit tests for SupervisorAgent."""

import asyncio
import time
from collections.abc import Callable
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from quietpost.agent.kernel import AgentKernel, AgentState
from quietpost.agent.supervisor import SupervisorAgent
from quietpost.models.provider import ModelResponse
from quietpost.models.router import ModelRouter


def _response(content: str) -> ModelResponse:
    return ModelResponse(
        content=content,
        model="test",
        input_tokens=1,
        output_tokens=1,
        latency_ms=1.0,
        raw={},
    )


class _WorkerKernel:
    """Worker that sleeps briefly so concurrency is observable."""

    async def run(
        self,
        user_input: str,
        session_id: str | None = None,
        _allow_lats: bool = False,
        _typed: str | None = None,
    ) -> AgentState:
        await asyncio.sleep(0.05)
        return AgentState(
            session_id=session_id or "worker",
            user_input=user_input,
            final_answer=f"done: {user_input}",
            status="complete",
        )


@pytest.mark.asyncio
async def test_supervisor_runs_subtasks_in_parallel() -> None:
    """SupervisorAgent runs worker kernels concurrently."""
    router = MagicMock(spec=ModelRouter)
    router.complete = AsyncMock(
        side_effect=[
            _response('["a", "b", "c"]'),
            _response("aggregate"),
        ]
    )
    factory = cast(Callable[[], AgentKernel], lambda: _WorkerKernel())
    supervisor = SupervisorAgent(factory, router, max_workers=3)

    start = time.monotonic()
    result = await supervisor.run("task", "s")
    elapsed = time.monotonic() - start

    assert result.status == "complete"
    assert [state.final_answer for state in result.sub_states] == ["done: a", "done: b", "done: c"]
    assert elapsed < 0.13


@pytest.mark.asyncio
async def test_supervisor_aggregation_receives_all_results() -> None:
    """SupervisorAgent aggregation is called with every worker result."""
    router = MagicMock(spec=ModelRouter)
    router.complete = AsyncMock(return_value=_response('["a", "b"]'))
    factory = cast(Callable[[], AgentKernel], lambda: _WorkerKernel())
    supervisor = SupervisorAgent(factory, router, max_workers=2)
    supervisor._aggregate = AsyncMock(return_value="final")  # type: ignore[method-assign]

    result = await supervisor.run("task", "s")

    supervisor._aggregate.assert_awaited_once()
    assert supervisor._aggregate.await_args is not None
    passed_states = supervisor._aggregate.await_args.args[0]
    assert [state.final_answer for state in passed_states] == ["done: a", "done: b"]
    assert result.final_answer == "final"
