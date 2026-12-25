"""Supervisor-worker orchestration for parallel multi-agent tasks."""

import asyncio
from collections.abc import Callable
from typing import Literal
from uuid import uuid4

import structlog
from pydantic import BaseModel, Field

from quietpost.agent.kernel import AgentKernel, AgentState
from quietpost.models.origin import Origin
from quietpost.models.parsing import extract_string_list
from quietpost.models.provider import GenerationConfig, Message
from quietpost.models.router import ModelCapability, ModelRouter
from quietpost.observability.tracing import get_tracer

logger = structlog.get_logger(__name__)
_tracer = get_tracer(__name__)


class SubTask(BaseModel):
    """A self-contained task assigned to a worker agent."""

    id: str
    description: str
    assigned_to: str
    result: AgentState | None = None
    status: Literal["pending", "running", "done", "failed"] = "pending"


class SupervisorResult(BaseModel):
    """Result from supervisor-worker orchestration."""

    session_id: str
    task: str
    subtasks: list[SubTask] = Field(default_factory=list)
    sub_states: list[AgentState] = Field(default_factory=list)
    final_answer: str
    status: Literal["complete", "failed"]


class SupervisorAgent:
    """Orchestrates multiple AgentKernel workers in parallel."""

    def __init__(
        self,
        kernel_factory: Callable[[], AgentKernel],
        router: ModelRouter,
        max_workers: int = 3,
    ) -> None:
        self._kernel_factory = kernel_factory
        self._router = router
        self._max_workers = max_workers

    async def run(self, task: str, session_id: str) -> SupervisorResult:
        """Decompose a task, run workers in parallel, and aggregate outputs."""
        with _tracer.start_as_current_span("supervisor.run") as span:
            span.set_attribute("session_id", session_id)
            span.set_attribute("supervisor.max_workers", self._max_workers)
            subtasks = await self._decompose(task)
            span.set_attribute("supervisor.subtask_count", len(subtasks))
            if not subtasks:
                return SupervisorResult(
                    session_id=session_id,
                    task=task,
                    subtasks=[],
                    sub_states=[],
                    final_answer="Supervisor could not decompose the task.",
                    status="failed",
                )

            runnable = subtasks[: self._max_workers]
            sub_states = await asyncio.gather(
                *(self._run_subtask(subtask, session_id, task) for subtask in runnable)
            )
            final_answer = await self._aggregate(sub_states, task)
            return SupervisorResult(
                session_id=session_id,
                task=task,
                subtasks=runnable,
                sub_states=sub_states,
                final_answer=final_answer,
                status="complete" if final_answer else "failed",
            )

    async def _decompose(self, task: str) -> list[SubTask]:
        """Return independent sub-tasks that can run in parallel."""
        with _tracer.start_as_current_span("supervisor.decompose") as span:
            span.set_attribute("model_name", self._router.route(ModelCapability.REASONING))
            response = await self._router.complete(
                ModelCapability.REASONING,
                [
                    Message(
                        role="system",
                        content=(
                            "Decompose this task into independent sub-tasks that can be "
                            "worked on in parallel. Each sub-task must be self-contained. "
                            "Output JSON array of sub-task descriptions. Maximum 4 sub-tasks."
                        ),
                        origin=Origin.QUIETPOST,
                    ),
                    Message(role="user", content=task, origin=Origin.USER),
                ],
                GenerationConfig(temperature=0.2, max_tokens=1024),
            )
        descriptions = _parse_json_list(response.content)
        return [
            SubTask(
                id=uuid4().hex,
                description=description,
                assigned_to=f"worker-{idx + 1}",
            )
            for idx, description in enumerate(descriptions[:4])
        ]

    async def _aggregate(self, sub_results: list[AgentState], original_task: str) -> str:
        """Synthesize worker outputs into a coherent final answer."""
        outputs = "\n\n".join(
            f"Worker {idx + 1} ({state.status}): {state.final_answer or ''}"
            for idx, state in enumerate(sub_results)
        )
        with _tracer.start_as_current_span("supervisor.aggregate") as span:
            span.set_attribute("model_name", self._router.route(ModelCapability.REASONING))
            span.set_attribute("supervisor.sub_result_count", len(sub_results))
            response = await self._router.complete(
                ModelCapability.REASONING,
                [
                    Message(
                        role="system",
                        content=(
                            "You are synthesizing the results of parallel research tasks. "
                            "Combine the following results into a coherent, well-structured "
                            "answer to the original task."
                        ),
                        origin=Origin.QUIETPOST,
                    ),
                    Message(
                        role="user",
                        content=f"Original task: {original_task}\n\nSub-results:\n{outputs}",
                        # The workers may have read files or pages.
                        origin=Origin.OUTSIDE,
                    ),
                ],
                GenerationConfig(temperature=0.2, max_tokens=2048),
            )
        return response.content.strip()

    async def _run_subtask(self, subtask: SubTask, session_id: str, task: str) -> AgentState:
        """Run one worker kernel and attach the result to the subtask.

        A model wrote the subtask, so the worker's guards go by the user's own task: text
        that the task quotes can come back here without its quotation marks.
        """
        with _tracer.start_as_current_span("supervisor.worker") as span:
            span.set_attribute("session_id", session_id)
            span.set_attribute("worker_id", subtask.assigned_to)
            subtask.status = "running"
            kernel = self._kernel_factory()
            try:
                state = await kernel.run(
                    subtask.description,
                    session_id=f"{session_id}-{subtask.assigned_to}",
                    _allow_lats=False,
                    _typed=task,
                )
                span.set_attribute("step_count", state.steps_taken)
                subtask.result = state
                subtask.status = "done" if state.status == "complete" else "failed"
                return state
            except Exception as exc:
                logger.warning("supervisor_worker_failed", subtask=subtask.id, error=str(exc))
                state = AgentState(
                    session_id=f"{session_id}-{subtask.assigned_to}",
                    user_input=subtask.description,
                    final_answer=str(exc),
                    status="failed",
                )
                subtask.result = state
                subtask.status = "failed"
                return state


def _parse_json_list(raw: str) -> list[str]:
    """Parse an LLM JSON array response (fenced or wrapped), falling back to lines."""
    return extract_string_list(raw, keys=("subtasks", "tasks", "steps"))
