from __future__ import annotations

import asyncio
import contextlib
import signal
from typing import TYPE_CHECKING

import uvicorn

from hoyo_buddy.bot.interactions import InteractionsServer
from hoyo_buddy.bot.runtime import create_bot
from hoyo_buddy.config import CONFIG
from hoyo_buddy.utils import setup_async_event_loop, setup_logging, setup_sentry, wrap_task_factory

if TYPE_CHECKING:
    from collections.abc import Generator


class DrainableServer(uvicorn.Server):
    # uvicorn re-raises the shutdown signal when serve() returns, and the KeyboardInterrupt would
    # cancel the drain, so main() installs the signal handlers instead
    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


async def main() -> None:
    port = CONFIG.interactions_port
    if port is None:
        msg = "Interactions port is not set, pass --interactions_port."
        raise RuntimeError(msg)
    if CONFIG.discord_public_key is None:
        msg = "DISCORD_PUBLIC_KEY is not set."
        raise RuntimeError(msg)

    wrap_task_factory()
    # One file per port, because the old and new worker run side by side during a deploy
    setup_logging(f"logs/interactions_{port}.log")
    setup_async_event_loop()
    setup_sentry(CONFIG.bot_sentry_dsn)

    async with create_bot(gateway=False) as bot:
        # Logging in runs setup_hook (cogs, translator, process pool) without opening a gateway
        await bot.login(CONFIG.discord_token)
        server = InteractionsServer(bot, CONFIG.discord_public_key)

        config = uvicorn.Config(
            server.app, host=CONFIG.interactions_host, port=port, log_config=None, log_level=None
        )
        uvicorn_server = DrainableServer(config)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, uvicorn_server.handle_exit, sig, None)

        # Returns on SIGINT/SIGTERM once the socket is closed, so the proxy already sends new
        # interactions to the other worker while this one drains
        await uvicorn_server.serve()
        await server.drain()


if __name__ == "__main__":
    try:
        import uvloop
    except ImportError:
        asyncio.run(main())
    else:
        uvloop.run(main())
