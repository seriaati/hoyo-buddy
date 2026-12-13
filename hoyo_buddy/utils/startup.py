from __future__ import annotations

import asyncio
import sys
from typing import TYPE_CHECKING, Any

import sentry_sdk
from loguru import logger
from sentry_sdk.integrations.aiohttp import AioHttpIntegration
from sentry_sdk.integrations.asyncpg import AsyncPGIntegration
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.integrations.loguru import LoguruIntegration
from sentry_sdk.integrations.redis import RedisIntegration

from hoyo_buddy.config import CONFIG
from hoyo_buddy.constants import DRAW_TRACES_SAMPLE_RATE, DRAW_TRANSACTION_OP
from hoyo_buddy.utils.misc import get_project_version, should_capture_error

if TYPE_CHECKING:
    from collections.abc import Coroutine

    from sentry_sdk.types import Event, Hint, SamplingContext

__all__ = ("setup_async_event_loop", "setup_sentry", "wrap_task_factory")

_tasks_set: set[asyncio.Task[Any] | asyncio.Future[Any]] = set()


def wrap_task_factory() -> None:
    loop = asyncio.get_running_loop()
    original_factory = loop.get_task_factory()

    async def coro_wrapper(coro: Coroutine[Any, Any, Any], coro_name: str | None = None) -> Any:
        try:
            return await coro
        except Exception as e:
            if should_capture_error(e):
                name = coro_name or getattr(coro, "__name__", str(coro))
                if CONFIG.sentry:
                    logger.warning(f"Error in task {name!r}: {e}, capturing exception")
                    sentry_sdk.capture_exception(e)
                else:
                    logger.exception(f"Error in task {name!r}: {e}")

            # Still raise the exception, so errors like `StopAsyncIteration` can work properly
            raise

    def new_factory(
        loop: asyncio.AbstractEventLoop, coro: Coroutine[Any, Any, Any], **kwargs
    ) -> asyncio.Task[Any] | asyncio.Future[Any]:
        wrapped_coro = coro_wrapper(coro, coro_name=kwargs.get("name"))

        if original_factory is not None:
            t = original_factory(loop, wrapped_coro, **kwargs)
        else:
            t = asyncio.Task(wrapped_coro, loop=loop, **kwargs)

        _tasks_set.add(t)
        t.add_done_callback(_tasks_set.discard)
        return t

    loop.set_task_factory(new_factory)


# Generic handlers that log many unrelated problems from one line
_UNGROUPED_CALL_SITES = {
    ("asyncio.base_events", "default_exception_handler"),
    ("hoyo_buddy.bot.bot", "asyncio_erorr_handler"),
}


def _group_logs_by_call_site(event: Event, hint: Hint) -> Event:
    record = hint.get("log_record")
    if (
        record is not None
        and "exception" not in event
        and (record.name, record.funcName) not in _UNGROUPED_CALL_SITES
    ):
        event["fingerprint"] = [record.name, record.funcName, str(record.lineno)]
    return event


def _sample_traces(sampling_context: SamplingContext) -> float:
    # Ignores incoming traces' sampling decisions on purpose, so only card renders are traced
    if sampling_context["transaction_context"]["op"] == DRAW_TRANSACTION_OP:
        return DRAW_TRACES_SAMPLE_RATE
    return 0.0


def setup_sentry(sentry_dsn: str | None) -> None:
    if not CONFIG.sentry:
        logger.info("Sentry is disabled in the configuration.")
        return

    if sentry_dsn is None:
        logger.warning("Sentry DSN is not set, skipping Sentry initialization.")
        return

    sentry_sdk.init(
        dsn=sentry_dsn,
        integrations=[LoguruIntegration(event_format="{name}:{function}:{line} - {message}")],
        disabled_integrations=[
            LoggingIntegration(),  # To avoid duplicate logs with loguru
            RedisIntegration(),  # Too noisy
            AsyncPGIntegration(),  # Too noisy
            AioHttpIntegration(),  # Too noisy
        ],
        environment=CONFIG.env,
        release=get_project_version(),
        enable_logs=True,
        before_send=_group_logs_by_call_site,
        traces_sampler=_sample_traces,
    )


def setup_async_event_loop() -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
