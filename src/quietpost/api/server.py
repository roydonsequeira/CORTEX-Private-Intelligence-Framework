"""FastAPI application factory for Quietpost."""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from importlib.metadata import PackageNotFoundError, version
from typing import Any, cast

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from quietpost.agent.kernel import AgentKernel
from quietpost.agent.supervisor import SupervisorAgent
from quietpost.api.middleware.auth import APIKeyMiddleware
from quietpost.api.middleware.rate_limit import RateLimitMiddleware
from quietpost.api.middleware.telemetry import telemetry_middleware
from quietpost.api.routes import chat, connections, health, inbox, memory, replies, tasks, tools
from quietpost.api.task_store import create_task_store
from quietpost.api.web import mount_ui
from quietpost.config import get_settings
from quietpost.config.settings import Settings
from quietpost.exceptions import QuietpostModelError
from quietpost.memory.episodic import EpisodicMemory
from quietpost.memory.manager import MemoryManager
from quietpost.memory.procedural import ProceduralMemory
from quietpost.memory.semantic import SemanticMemory
from quietpost.memory.working import WorkingMemory
from quietpost.models.factory import create_provider, ensure_models_run_here
from quietpost.models.provider import ModelProvider
from quietpost.models.router import ModelRouter
from quietpost.observability.logging import configure_logging
from quietpost.observability.metrics import setup_metrics
from quietpost.observability.tracing import setup_tracing, shutdown_tracing
from quietpost.tools.builtin import register_builtin_tools
from quietpost.tools.registry import ToolRegistry
from quietpost.trust import guard, watch

logger = structlog.get_logger(__name__)


def _package_version() -> str:
    """The installed quietpost version, so the API docs match pyproject.toml."""
    try:
        return version("quietpost")
    except PackageNotFoundError:  # running from a source tree that was never installed
        return "0+unknown"


def create_app() -> FastAPI:
    """Return the Quietpost FastAPI application."""
    app = FastAPI(
        title="Quietpost",
        description="A private AI chief of staff that runs on your own machine.",
        version=_package_version(),
        lifespan=_lifespan,
    )
    settings = get_settings()
    # add_middleware wraps outward, so the last one added runs first. CORS is
    # added last so that 401/429 responses from the inner layers still carry
    # CORS headers — otherwise the browser reports them as opaque network errors.
    app.middleware("http")(telemetry_middleware)
    app.add_middleware(APIKeyMiddleware, api_key=settings.api_key)
    app.add_middleware(
        RateLimitMiddleware,
        enabled=settings.rate_limit.enabled,
        requests_per_minute=settings.rate_limit.requests_per_minute,
        chat_requests_per_minute=settings.rate_limit.chat_requests_per_minute,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_origin_regex=settings.cors_origin_regex,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # Outermost: reject requests addressed to any other host name. A web page on
    # an attacker's domain that re-resolves to 127.0.0.1 (DNS rebinding) is
    # same-origin to itself, so CORS alone would not stop it from driving the agent.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    app.add_exception_handler(QuietpostModelError, _model_error_handler)
    app.add_exception_handler(Exception, _unhandled_error_handler)
    app.include_router(chat.router)
    app.include_router(tasks.router)
    app.include_router(memory.router)
    app.include_router(tools.router)
    app.include_router(health.router)
    app.include_router(inbox.router)
    app.include_router(replies.router)
    app.include_router(connections.router)
    app.state.audit_results = inbox.AuditResults()
    # Last, so every API route above matches first.
    mount_ui(app)
    FastAPIInstrumentor.instrument_app(app)
    return app


async def _model_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Model server problems are a dependency outage (503), with the actionable message."""
    return JSONResponse(status_code=503, content={"detail": str(exc)})


async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Return a JSON error body (not a bare 'Internal Server Error') for any bug."""
    logger.exception("unhandled_error", path=request.url.path, error=str(exc))
    return JSONResponse(
        status_code=500,
        content={"detail": f"Internal error: {type(exc).__name__}: {exc}"},
    )


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize singleton runtime services for the process."""
    settings = get_settings()
    configure_logging(settings.log_level)
    watch.start()
    try:
        async with _services(app, settings):
            yield
    finally:
        await asyncio.to_thread(watch.stop)


@asynccontextmanager
async def _services(app: FastAPI, settings: Settings) -> AsyncIterator[None]:
    """Everything the routes use, started and stopped with the server."""
    export_to = await asyncio.to_thread(_trace_endpoint, settings)
    setup_tracing("quietpost-api", export_to, enabled=bool(export_to))
    setup_metrics(export_to or None)

    # Refuses a model server on a public address, or a model that runs on another
    # computer, before anything is sent to it.
    provider = await create_provider(settings)
    await _check_models(provider, settings)

    episodic = EpisodicMemory(settings.db_path)
    semantic = SemanticMemory(
        settings.chroma_path,
        settings.embed_model,
        provider,
        episodic_memory=episodic,
        consolidation_model=settings.chat_model,
    )
    procedural = ProceduralMemory(settings.chroma_path, settings.embed_model, provider)
    memory_manager = MemoryManager(
        WorkingMemory(),
        episodic,
        semantic,
        procedural,
        consolidation_enabled=settings.memory_consolidation,
        min_relevance=settings.semantic_min_relevance,
    )
    await memory_manager.initialize()

    router = ModelRouter(provider, settings)
    tool_registry = ToolRegistry(settings)
    register_builtin_tools(tool_registry, settings, semantic)
    tool_registry.load_plugins(settings.plugins_dir)
    kernel = AgentKernel(router, tool_registry, memory_manager, settings)
    supervisor = SupervisorAgent(
        lambda: AgentKernel(router, tool_registry, memory_manager, settings),
        router,
        max_workers=settings.supervisor.max_workers,
    )

    app.state.settings = settings
    app.state.model_provider = provider
    app.state.model_router = router
    app.state.memory_manager = memory_manager
    app.state.episodic_memory = episodic
    app.state.semantic_memory = semantic
    app.state.procedural_memory = procedural
    app.state.tool_registry = tool_registry
    app.state.agent_kernel = kernel
    app.state.supervisor_agent = supervisor
    app.state.started_at = time.monotonic()
    app.state.task_queue = asyncio.PriorityQueue()
    task_store = create_task_store(settings)
    await task_store.initialize()
    app.state.task_store = task_store
    app.state.shutting_down = False
    app.state.in_flight_runs = 0
    app.state.task_worker = asyncio.create_task(_task_worker(app))
    warmup = (
        asyncio.create_task(_warm_up(provider, settings))
        if settings.warmup_on_startup
        else None
    )
    logger.info(
        "quietpost_ready",
        model=settings.chat_model,
        model_server=settings.model_server,
        tools=[schema.name for schema in tool_registry.list_tools()],
    )

    try:
        yield
    finally:
        logger.info("Quietpost shutting down gracefully")
        app.state.shutting_down = True
        if warmup is not None and not warmup.done():
            warmup.cancel()
        await _wait_for_in_flight(app)
        app.state.task_worker.cancel()
        with suppress(asyncio.CancelledError):
            await app.state.task_worker
        await memory_manager.drain()
        await provider.aclose()
        shutdown_tracing()


def _trace_endpoint(settings: Settings) -> str:
    """Where traces and metrics are sent, or "" when they aren't."""
    if not settings.telemetry_enabled or not settings.otel_endpoint:
        return ""
    try:
        guard.announce("traces", settings.otel_endpoint)
    except guard.Refused as refused:
        logger.warning("trace_export_off", reason=str(refused))
        return ""
    return settings.otel_endpoint


async def _check_models(provider: ModelProvider, settings: Settings) -> None:
    """Log, at startup, exactly which configured models are missing and how to fix it.

    Raises QuietpostConfigError, so the server doesn't start, when Ollama passes a
    configured model on to another computer.
    """
    if not await provider.health_check():
        logger.critical(
            "model_server_unreachable",
            model_server=settings.model_server,
            url=provider.base_url,
            fix=f"{start_server_fix(settings)}, then restart Quietpost.",
        )
        return
    try:
        available = set(await provider.list_models())
    except QuietpostModelError as exc:
        logger.warning("list_models_failed", error=str(exc))
        return
    for model in missing_models(settings, available):
        logger.critical("model_missing", model=model, fix=missing_model_fix(settings, model))
    await ensure_models_run_here(provider, settings)


def missing_models(settings: Settings, available: set[str]) -> list[str]:
    """Return configured models the model server does not have (":latest" is implied)."""
    names = available | {name.removesuffix(":latest") for name in available}
    configured = dict.fromkeys(settings.configured_models.values())
    return [model for model in configured if model not in names]


def start_server_fix(settings: Settings) -> str:
    """How to start the configured model server."""
    if settings.model_server == "ollama":
        return "Start Ollama (`ollama serve` or the Ollama app)"
    return "Start your model server (LM Studio's local server, llama-server or vLLM)"


def missing_model_fix(settings: Settings, model: str) -> str:
    """How to get a missing model onto the configured model server."""
    if settings.model_server == "ollama":
        return f"ollama pull {model}"
    return f"load {model} in your model server, or set the *_model settings to models it lists"


async def _warm_up(provider: ModelProvider, settings: Settings) -> None:
    """Load the chat and embedding models in the background so the first request is fast."""
    started = time.monotonic()
    try:
        await provider.warmup(settings.chat_model)
        await provider.embed(settings.embed_model, "warm-up")
        logger.info(
            "models_warm",
            model=settings.chat_model,
            seconds=round(time.monotonic() - started, 1),
        )
    except Exception as exc:  # warm-up is an optimisation, never fatal
        logger.warning("model_warmup_failed", error=str(exc))


async def _task_worker(app: FastAPI) -> None:
    """Background worker for fire-and-forget agent tasks."""
    while True:
        _rank, _seq, item = await app.state.task_queue.get()
        task_id = item["task_id"]
        await app.state.task_store.set(task_id, {"task_id": task_id, "status": "running"})
        try:
            result = await _run_orchestrated_task(app, item)
            await app.state.task_store.set(
                task_id, {"task_id": task_id, "status": "done", "result": result}
            )
        except Exception as exc:
            await app.state.task_store.set(
                task_id,
                {"task_id": task_id, "status": "failed", "error": str(exc)},
            )
        finally:
            app.state.task_queue.task_done()


async def _run_orchestrated_task(app: FastAPI, item: dict[str, str]) -> dict[str, Any]:
    """Dispatch a queued task to single-agent, LATS, or supervisor orchestration."""
    orchestration = item.get("orchestration", "single")
    if orchestration == "supervisor":
        result = await app.state.supervisor_agent.run(item["task"], task_session_id(item["task_id"]))
        return cast(dict[str, Any], result.model_dump(mode="json"))
    state = await app.state.agent_kernel.run(
        item["task"],
        session_id=task_session_id(item["task_id"]),
        use_lats=orchestration == "lats",
    )
    return cast(dict[str, Any], state.model_dump(mode="json"))


def task_session_id(task_id: str) -> str:
    """Return a deterministic session id for queued task work."""
    return f"task-{task_id}"


async def _wait_for_in_flight(app: FastAPI, timeout_seconds: float = 30.0) -> None:
    """Wait for in-flight agent runs to drain up to a timeout."""
    deadline = time.monotonic() + timeout_seconds
    while getattr(app.state, "in_flight_runs", 0) > 0 and time.monotonic() < deadline:
        await asyncio.sleep(0.1)
