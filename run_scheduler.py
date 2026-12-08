import asyncio
import signal

import aiohttp
import asyncpg
from loguru import logger

from hoyo_buddy.config import CONFIG
from hoyo_buddy.db.pgsql import Database
from hoyo_buddy.l10n import translator
from hoyo_buddy.scheduler.main import Scheduler
from hoyo_buddy.utils import setup_async_event_loop, setup_logging, setup_sentry, wrap_task_factory


async def main() -> None:
    wrap_task_factory()
    setup_logging("logs/scheduler.log")
    setup_async_event_loop()
    setup_sentry(CONFIG.scheduler_sentry_dsn)

    async with (
        asyncpg.create_pool(CONFIG.db_url) as pool,
        Database(),
        translator,
        aiohttp.ClientSession() as session,
    ):
        scheduler = Scheduler(session, pool)
        scheduler.start()

        # Replaces asyncio.run's SIGINT handler, which would cancel tasks mid-account
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)

        await stop.wait()
        logger.info("Shutting down scheduler")
        await scheduler.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
