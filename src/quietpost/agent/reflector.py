"""Reflector — evaluates each step and halts the loop if no progress is made."""

from typing import TYPE_CHECKING

import structlog

from quietpost.exceptions import QuietpostModelError
from quietpost.models.origin import Origin
from quietpost.models.parsing import extract_json
from quietpost.models.provider import GenerationConfig, Message
from quietpost.models.router import ModelCapability, ModelRouter
from quietpost.observability.tracing import get_tracer

if TYPE_CHECKING:
    from quietpost.agent.kernel import AgentState

logger = structlog.get_logger(__name__)
_tracer = get_tracer(__name__)

_SYSTEM_PROMPT = """\
You are a strict progress evaluator. Respond ONLY with valid JSON: \
{"progress": true} or {"progress": false}. \
"progress" is true if the last step meaningfully advanced the task goal.
"""

# Consecutive non-progress steps before the loop is declared stalled.
_STALL_THRESHOLD = 2


class Reflector:
    """Self-critique pass after each executor step.

    A step whose tool calls all succeeded (and were not repeats) is progress by
    construction, and the kernel records it with ``record_progress`` without a
    model call. Only ambiguous steps — failed or repeated tool calls — are sent
    to the model for judgement, which keeps the common path fast.
    """

    def __init__(self, router: ModelRouter) -> None:
        self._router = router
        self._consecutive_no_progress: int = 0

    def record_progress(self) -> None:
        """Note a step that clearly advanced the task."""
        self._consecutive_no_progress = 0

    async def evaluate(self, state: "AgentState") -> "AgentState":
        """Ask the model whether the last step made progress; mark the run stalled
        (``status="failed"``) after two consecutive non-progress steps.

        The reflector is advisory: if the model call itself fails, the step is
        treated as progress rather than failing the run.
        """
        if state.status in ("complete", "failed"):
            return state

        last_message = state.messages[-1] if state.messages else None
        messages = [
            Message(role="system", content=_SYSTEM_PROMPT, origin=Origin.QUIETPOST),
            Message(
                role="user",
                content=(
                    f"Original task: {state.user_input}\n"
                    f"Steps taken so far: {state.steps_taken}\n"
                    f"Last step output: {last_message.content[:500] if last_message else ''}"
                ),
                # Only a yes or no comes back, so the text can't get any further.
                origin=last_message.origin if last_message else Origin.USER,
            ),
        ]

        try:
            with _tracer.start_as_current_span("reflector.evaluate") as span:
                span.set_attribute("session_id", state.session_id)
                span.set_attribute("step_count", state.steps_taken)
                span.set_attribute("model_name", self._router.route(ModelCapability.FAST))
                response = await self._router.complete(
                    ModelCapability.FAST,
                    messages,
                    GenerationConfig(temperature=0.0, max_tokens=32),
                )
            made_progress = self._parse_progress(response.content)
        except QuietpostModelError as exc:
            logger.warning("reflector_unavailable", error=str(exc), session_id=state.session_id)
            made_progress = True

        if made_progress:
            self._consecutive_no_progress = 0
        else:
            self._consecutive_no_progress += 1
            logger.info(
                "reflector_no_progress",
                consecutive=self._consecutive_no_progress,
                session_id=state.session_id,
            )
            if self._consecutive_no_progress >= _STALL_THRESHOLD:
                state.status = "failed"
                state.stalled = True

        return state

    def _parse_progress(self, raw: str) -> bool:
        """Parse the model's JSON progress signal, defaulting to True on parse error."""
        data = extract_json(raw)
        if isinstance(data, dict):
            return bool(data.get("progress", True))
        if isinstance(data, bool):
            return data
        lowered = raw.lower()
        return not ("false" in lowered and "true" not in lowered)
