import asyncio
import contextlib
import tracemalloc

import aiohttp.http_websocket
import discord

from hoyo_buddy.bot.runtime import create_bot
from hoyo_buddy.config import CONFIG
from hoyo_buddy.utils import setup_async_event_loop, setup_logging, setup_sentry, wrap_task_factory

tracemalloc.start()

discord.VoiceClient.warn_nacl = False


async def main() -> None:
    wrap_task_factory()
    setup_logging("logs/hoyo_buddy.log")
    setup_async_event_loop()
    setup_sentry(CONFIG.bot_sentry_dsn)

    with contextlib.suppress(
        KeyboardInterrupt, asyncio.CancelledError, aiohttp.http_websocket.WebSocketError
    ):
        async with create_bot(gateway=True) as bot:
            await bot.start(CONFIG.discord_token)


if __name__ == "__main__":
    try:
        import uvloop
    except ImportError:
        asyncio.run(main())
    else:
        uvloop.run(main())
